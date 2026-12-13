"""Sales report of the shop, Python side."""


def build_report(rows):
    """Sum the rows into one report."""
    return {"total": sum(rows), "count": len(rows)}
