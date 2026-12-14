; References and bindings in TypeScript and JavaScript (pass 1). Written for EsWorkflow after the
; upstream tags.scm of tree-sitter-javascript and tree-sitter-typescript (MIT, licenses next to
; this file). A block between "; only: <grammars>" and "; end only" is used for those grammars.
;
; The query finds the places; extract.py reads the small subtree of each one, and gives it its
; owner node and scopes from byte ranges.

; scopes: every function-like construct (named, arrow, method, anonymous callback)
[
  (function_declaration)
  (generator_function_declaration)
  (function_expression)
  (generator_function)
  (arrow_function)
  (method_definition)
] @scope

; imports and exports at module level
(program (import_statement) @import)
(program (export_statement) @export)

; calls: f(), a.b.c(), new C(), require('x'), import('x')
(call_expression function: (_) @callee) @call
(new_expression constructor: (_) @callee) @new

; names that a scope binds
(formal_parameters) @params
(arrow_function parameter: (identifier) @param)
(catch_clause parameter: (_) @param)
(for_in_statement left: (_) @param)
(variable_declarator name: (_) @decl.name) @decl

; class C extends B implements I
(class_heritage) @heritage

; only: javascript tsx
; <Comp />, <Ns.Comp>...</Ns.Comp> (the opening element only)
(jsx_opening_element name: (_) @jsx)
(jsx_self_closing_element name: (_) @jsx)
; end only
