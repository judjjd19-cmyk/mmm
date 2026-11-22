"""Small native decoder for JSON-escaped Java fragments inside host frames.

This owns the JSON envelope and the outer Java expression or statement shapes.
The Java parser, state checks and compiler still validate the assembled member.
There is no source, literal, statement or identifier length cap.
"""
from __future__ import annotations

import json
import string
from collections.abc import Mapping
from functools import lru_cache

_START = string.ascii_letters + "_$"
_CONTINUE = _START + string.digits
_UNIT_WORDS = ("package", "import", "public", "protected", "private")


def _identifier_grammar(forbidden):
    """A finite keyword trie; adjacent identifier pieces cannot bypass a word."""
    prefixes = {word[:index] for word in forbidden for index in range(len(word) + 1)}
    names = {prefix: f"word-{index}" for index, prefix in enumerate(sorted(prefixes))}
    rules = []
    for prefix in sorted(prefixes):
        children = {word[len(prefix)] for word in forbidden if word.startswith(prefix) and len(word) > len(prefix)}
        allowed = ''.join(char for char in (_CONTINUE if prefix else _START) if char not in children)
        options = [f'[{allowed}] id-continue*', r'[\u0080-\uffff] id-continue*']
        options.extend(json.dumps(char) + ' ' + names[prefix + char] for char in sorted(children))
        if prefix and prefix not in forbidden:
            options.append('""')
        rules.append(names[prefix] + ' ::= ' + ' | '.join(options))
    return '\n'.join(['identifier ::= ' + names[''], *rules])


def _lexical_rules():
    literals = {"jquote": '\\"', "jbackslash": '\\\\', "newline": '\\n', "carriage": '\\r',
                "tab": '\\t', "backspace": '\\b', "formfeed": '\\f', "slash-escape": '\\/',
                "unicode-start": '\\u'}
    rules = [name + ' ::= ' + json.dumps(value) for name, value in literals.items()]
    return '\n'.join(rules) + r'''
ws ::= [ \t\n\r]*
id-continue ::= [A-Za-z0-9_$] | [\u0080-\uffff]
any-id ::= ([A-Za-z_$] | [\u0080-\uffff]) id-continue*
hex ::= [0-9a-fA-F]
safe-unicode ::= [1-9a-fA-F] hex hex hex | "0" [1-9a-fA-F] hex hex | "00" [01346789a-fA-F] hex | "002" [01345689a-fA-F] | "005" [0-9aAbBdDeEfF]
unicode-escape ::= unicode-start safe-unicode
short-escape ::= newline | carriage | tab | backspace | formfeed | slash-escape
string-char ::= [^"\\\x00-\x1f]
char-char ::= [^'"\\\x00-\x1f]
java-escape ::= jbackslash (jquote | jbackslash | [^u"\\\x00-\x1f] | "u"+ safe-unicode)
java-string ::= jquote (string-char | java-escape | short-escape | unicode-escape)* jquote
java-char ::= "'" (char-char | jquote | java-escape | short-escape | unicode-escape)+ "'"
text-continuation ::= jbackslash (newline | carriage newline?)
text-non-quote ::= string-char | java-escape | short-escape | unicode-escape | text-continuation
text-block ::= jquote jquote jquote (text-non-quote | jquote text-non-quote | jquote jquote text-non-quote)* jquote jquote jquote
comment-escape ::= jquote | jbackslash (jbackslash | [^u"\\\x00-\x1f])
trailing-line-comment ::= "//" ([^"\\\x00-\x1f] | comment-escape | tab)*
line-comment ::= trailing-line-comment (newline | carriage newline?)
block-char ::= [^*"\\\x00-\x1f] | comment-escape | newline | carriage | tab | backspace | formfeed
block-non-end ::= [^*/"\\\x00-\x1f] | comment-escape | newline | carriage | tab | backspace | formfeed
block-comment ::= "/*" (block-char | "*"+ block-non-end)* "*"+ "/"
blank ::= " " | newline | carriage | tab | line-comment | block-comment
punctuation ::= [!#%&*+,\-./:<=>?@^|~]
number ::= [0-9] [A-Za-z0-9_.]*
atom ::= punctuation | ".class"
round ::= "(" inner-code ")"
square ::= "[" inner-code "]"
curly ::= "{" inner-code "}"
inner-sep ::= blank | atom | round | square | curly | ";"
inner-value ::= any-id | number | java-string | java-char | text-block
inner-code ::= inner-sep* (inner-value inner-sep+)* inner-value?
'''


_EXPRESSIONS = r'''
gap ::= blank*
space ::= blank+
type-argument ::= "?" (space ("extends" | "super") space type-reference)? | type-reference
type-arguments ::= "<" gap (type-argument (gap "," gap type-argument)*)? gap ">"
type-name ::= identifier (gap type-arguments)? (gap "." gap identifier (gap type-arguments)?)*
type-reference ::= type-name (gap "[" gap "]")*
array-initializer ::= "{" gap (array-value (gap "," gap array-value)* (gap ",")?)? gap "}"
array-value ::= expression | array-initializer
instance-creation ::= "new" space (type-arguments gap)? type-name gap round (gap curly)?
array-creation ::= "new" space type-name gap ("[" inner-code "]" gap)+ array-initializer?
delimited-literal ::= "." [0-9] [A-Za-z0-9_.]* | java-string | java-char | text-block
type-method-reference ::= type-reference gap "::" gap (type-arguments gap)? (identifier | "new")
word-primary ::= number | identifier | type-method-reference | instance-creation | array-creation | "switch" gap round gap curly
delimited-primary ::= delimited-literal | "(" gap expression gap ")"
primary ::= word-primary | delimited-primary
selector ::= "." gap (type-arguments gap)? (identifier | "class" | "new" space type-name gap round (gap curly)?)
postfix ::= selector | round | square | "::" gap (type-arguments gap)? (identifier | "new")
cast ::= "(" gap type-reference (gap "&" gap type-reference)* gap ")" gap (unary | lambda)
update-operator ::= "++" | "--"
unary-tail ::= (gap postfix)* (gap update-operator)?
delimited-unary ::= (update-operator | "+" | "-" | "!" | "~") gap unary | cast | delimited-primary unary-tail
unary ::= delimited-unary | word-primary unary-tail
binary-operator ::= "+" | "-" | "*" | "/" | "%" | "==" | "!=" | "<=" | ">=" | "<" | ">" | "&&" | "||" | "&" | "|" | "^" | "<<" | ">>" | ">>>"
assignment-operator ::= "=" | "+=" | "-=" | "*=" | "/=" | "%=" | "&=" | "|=" | "^=" | "<<=" | ">>=" | ">>>="
lambda-tail ::= gap "->" gap (curly | expression)
lambda ::= (identifier | round) lambda-tail
expression-tail ::= (gap binary-operator gap unary | space "instanceof" space type-reference (space identifier)?)* (gap "?" gap expression gap ":" gap expression)? (gap assignment-operator gap expression)?
expression ::= lambda | unary expression-tail
'''


_BLOCK_STATEMENTS = r'''
keyword-value ::= space expression | delimited-unary expression-tail | round lambda-tail
annotation ::= "@" gap type-name (gap round)?
variable ::= identifier (gap "[" gap "]")* (gap "=" gap array-value)?
local-variable ::= ("final" space | annotation gap)* type-reference space variable (gap "," gap variable)*
type-clause ::= space ("extends" | "implements" | "permits") space type-reference (gap "," gap type-reference)*
local-type ::= (annotation gap | ("abstract" | "final" | "strictfp" | "sealed" | "non-sealed" | "static") space)* ("class" | "record" | "enum" | "interface") space identifier (gap type-arguments)? (gap round)? type-clause* gap curly
expression-statement ::= instance-creation | update-operator gap primary (gap postfix)* | primary (gap postfix)* gap (round | update-operator | assignment-operator gap expression)
simple-statement ::= expression-statement | local-variable | "return" keyword-value? | "throw" keyword-value | "yield" keyword-value | "assert" keyword-value (gap ":" gap expression)? | ("break" | "continue") (space identifier)?
keyword-statement ::= gap (curly | ";") | space statement
controlled-statement ::= "if" gap round gap statement (gap "else" keyword-statement)? | ("for" | "while") gap round gap statement | "do" keyword-statement gap "while" gap round gap ";" | ("switch" | "synchronized") gap round gap curly | "try" gap round? gap curly (gap "catch" gap round gap curly)* (gap "finally" gap curly)?
statement ::= ";" | curly | local-type | controlled-statement | identifier gap ":" gap statement | simple-statement gap ";"
'''


def _fragment_structure(kind, allow_empty):
    if kind == "field":
        empty = ' | ""' if allow_empty else ''
        return f'fragment ::= gap array-value gap{empty}'
    # A dotted name alone is neither an invocation nor a declaration. Match
    # complete statement shapes so deleting whitespace cannot turn a package
    # header or an entire class into a valid method-body continuation.
    statements = "statement"
    constructor = ""
    if kind == "constructor":
        statements = "(statement | constructor-call)"
        constructor = ('constructor-call ::= (primary (gap postfix)* gap "." gap)? '
                       '(type-arguments gap)? "super" gap round gap ";" | '
                       'type-arguments gap "this" gap round gap ";"\n')
    return (_BLOCK_STATEMENTS + constructor
            + f'fragment ::= gap ({statements} gap)* trailing-line-comment?')


@lru_cache(maxsize=6)
def native_java_implementation_grammar(kind, allow_empty=False):
    """Constrain a field expression or body without a full recursive Java PEG."""
    if kind not in {"field", "method", "constructor"}:
        raise ValueError("JAVA_IMPLEMENTATION_GRAMMAR_KIND_INVALID: " + str(kind))
    forbidden = _UNIT_WORDS
    if kind == "field":
        forbidden += ("static", "final", "class", "interface", "enum", "void", "return")
    envelope = ('root ::= ws "{" ws ' + json.dumps('"implementation"')
                + ' ws ":" ws ' + json.dumps('"') + ' fragment ' + json.dumps('"') + ' ws "}" ws')
    return '\n'.join((envelope, _identifier_grammar(forbidden), _lexical_rules(),
                      _EXPRESSIONS, _fragment_structure(kind, allow_empty)))


def constrain_java_implementation(payload, request):
    """Use the same sampler contract in direct and wrapped native payloads."""
    metadata = getattr(request, "metadata", {})
    frame = metadata.get("mmm_source_declaration_frame") if isinstance(metadata, Mapping) else None
    if not isinstance(frame, Mapping) or metadata.get("mmm_source_implementation") is not True:
        return False
    payload.pop("response_format", None)
    payload.pop("json_schema", None)
    if metadata.get("mmm_decode_repetition_recovery") is True:
        # The first native member GBNF decode stalled on escaped whitespace.
        # Retry once with JSON-object transport; the unchanged host Java
        # parser, frame and compiler remain the acceptance authority.
        payload["response_format"] = {"type": "json_object"}
        payload.pop("grammar", None)
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        return True
    payload["grammar"] = native_java_implementation_grammar(frame["kind"], "empty_value" in frame)
    payload["chat_template_kwargs"] = {"enable_thinking": False}
    return True
