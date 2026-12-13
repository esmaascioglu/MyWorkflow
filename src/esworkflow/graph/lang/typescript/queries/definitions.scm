; Definitions in TypeScript and JavaScript. Adapted from the upstream tags.scm of
; tree-sitter-javascript and tree-sitter-typescript (MIT, licenses next to this file).
; A block between "; only: <grammars>" and "; end only" is used for those grammars only.
;
; The query finds candidates; extract.py applies the rules the query cannot express: depth
; (a `const` arrow only at module level or directly in a function body), the wrappers around an
; arrow (`as`, `satisfies`, `!`, parentheses, type assertions), `declare` statements, and
; containment from node ranges.

; function f() {} at any depth (overload signatures have no body and are not captured)
(function_declaration name: (identifier) @name) @definition.function
(generator_function_declaration name: (identifier) @name) @definition.function

; classes
(class_declaration name: (_) @name) @definition.class

; methods of a class: constructor, getters, setters, #private (not object-literal methods)
(class_body (method_definition name: (_) @name) @definition.method)

; const f = () => {}, const f = function () {}, const C = class {}
(variable_declarator name: (identifier) @name value: (_) @value) @definition.variable

; export default function () {}, export default () => {}, export default class {}
(export_statement value: [(function_expression) (arrow_function) (class)] @value) @definition.default

; only: javascript
; an arrow function or function expression in a class property
(class_body (field_definition property: (_) @name value: (_) @value) @definition.field)
; end only

; only: typescript tsx
(abstract_class_declaration name: (type_identifier) @name) @definition.class
(interface_declaration name: (type_identifier) @name) @definition.interface
(enum_declaration name: (identifier) @name) @definition.enum
(class_body (public_field_definition name: (_) @name value: (_) @value) @definition.field)
; end only
