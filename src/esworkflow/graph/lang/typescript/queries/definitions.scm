; Definitions in TypeScript and JavaScript. Adapted from the upstream tags.scm of
; tree-sitter-javascript and tree-sitter-typescript (MIT, licenses next to this file).
; A block between "; only: <grammars>" and "; end only" is used for those grammars only.

(function_declaration name: (identifier) @name) @definition.function
