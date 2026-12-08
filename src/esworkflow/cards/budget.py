"""Choose the cards for one hook call, inside the token and character budgets."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from esworkflow import db
from esworkflow.cards.card import Card, has_knowledge
from esworkflow.graph import query

MAX_CHARS = 9_500


@dataclass
class CardSet:
    cards: list[Card] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # already sent in this session
    cache_hits: int = 0
    cache_misses: int = 0
    over_session_budget: bool = False  # brief cards only: the session used its share

    @property
    def text(self) -> str | None:
        return "\n\n".join(c.text for c in self.cards) or None

    @property
    def tokens(self) -> int:
        return sum(c.tokens for c in self.cards)


def card_hash(text: str) -> str:
    return "sha1:" + hashlib.sha1(text.encode("utf-8")).hexdigest()


def get_card(ctx, node_id: str, detail: str, cardset: CardSet) -> Card:
    from esworkflow.cards import cache

    if detail == "full":  # a card with vector matches built outside the hook, if still valid
        vec_card = cache.cached(ctx, node_id, "full-vec")
        if vec_card is not None:
            cardset.cache_hits += 1
            return vec_card
    card, hit = cache.get_with_status(ctx, node_id, detail)
    if hit:
        cardset.cache_hits += 1
    else:
        cardset.cache_misses += 1
    return card


def session_tokens(ctx, session_id: str | None) -> int:
    """Tokens the hooks have added to this session so far."""
    if not session_id:
        return 0
    row = ctx.conn.execute(
        "SELECT coalesce(sum(tokens_added), 0) FROM hook_log WHERE session_id = ?", (session_id,)
    ).fetchone()
    return int(row[0])


def cards_for_edit(ctx, session_id: str, touched: list[str], neighbors: list[str]) -> CardSet:
    """Full cards for touched nodes that have a flag, a mistake or a memory (strongest flag
    first, then most mistakes) up to `cards.hook_budget_tokens`; brief cards for the rest and
    for flagged neighbours. Cards already sent in this session are skipped. Once the session's
    hook context reaches `context_window_tokens * session_share`, every card is brief. The
    budget changes only the amount of context, never a gate decision."""
    flags = query.all_flags(ctx)
    budget = ctx.config.hook_budget_tokens
    result = CardSet()
    result.over_session_budget = session_tokens(ctx, session_id) >= ctx.config.session_budget_tokens

    ranked = []
    for node_id in dict.fromkeys(touched):
        worth, rank, n_mistakes = has_knowledge(ctx, node_id, flags)
        if worth:
            ranked.append((rank, -n_mistakes, node_id))
    ranked.sort()
    touched_set = set(touched)
    flagged_neighbors = [
        n
        for n in dict.fromkeys(neighbors)
        if n not in touched_set and query.effective_flag(ctx, n, flags)
    ]

    plan: list[Card] = []
    used = 0
    overflow = result.over_session_budget
    for _, _, node_id in ranked:
        if not overflow:
            card = get_card(ctx, node_id, "full", result)
            if used + card.tokens <= budget:
                plan.append(card)
                used += card.tokens
                continue
            overflow = True
        plan.append(get_card(ctx, node_id, "brief", result))
    plan += [get_card(ctx, n, "brief", result) for n in flagged_neighbors]

    chars = 0
    sent: dict[str, Card] = {}
    for card in plan:
        node_id = card.node_id
        digest = card_hash(card.text)
        row = ctx.conn.execute(
            "SELECT card_hash FROM session_cards WHERE session_id = ? AND node_id = ?",
            (session_id, node_id),
        ).fetchone()
        if row is not None and row["card_hash"] == digest:
            result.skipped.append(node_id)
            continue
        extra = len(card.text) + (2 if result.cards else 0)
        if chars + extra > MAX_CHARS:
            break
        result.cards.append(card)
        chars += extra
        sent[node_id] = card
    if sent:
        from esworkflow.timeutil import utc_now

        now = utc_now()
        with db.transaction(ctx.conn):
            for node_id, card in sent.items():
                ctx.conn.execute(
                    "INSERT INTO session_cards(session_id, node_id, card_hash, detail, tokens, "
                    "sent_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session_id, node_id) DO "
                    "UPDATE SET card_hash = excluded.card_hash, detail = excluded.detail, "
                    "tokens = excluded.tokens, sent_at = excluded.sent_at",
                    (session_id, node_id, card_hash(card.text), card.detail, card.tokens, now),
                )
    return result
