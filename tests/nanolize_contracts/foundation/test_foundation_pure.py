from cockpit.lib.cache import strip_control, strip_control_keep_sgr
from cockpit.lib.capabilities import parse_capabilities
from cockpit.lib.cmux import parse_ports
from cockpit.lib.codename import ADJECTIVES, NOUNS, codename
from cockpit.lib.git import slugify
from cockpit.lib.stacks import chain_tip, stack_order


def test_slugify():
    assert slugify("Hello, World!") == "hello-world"
    assert slugify("") == ""
    assert slugify("---") == ""
    assert slugify("abc def ghi", max_len=4) == "abc"
    assert slugify("a" * 40) == "a" * 30
    assert slugify("abc def", max_len=3) == "abc"


def test_strip_control():
    assert strip_control("plain") == "plain"
    assert strip_control("a\x1b]8;;u\x07b") == "a�]8;;u�b"
    assert strip_control("a\nb\t") == "a�b�"
    assert strip_control("") == ""
    assert strip_control("\x7f\x9f") == "��"


def test_strip_control_keep_sgr():
    assert strip_control_keep_sgr("\x1b[1mhi\x1b[0m\nx\ty") == "\x1b[1mhi\x1b[0m\nx\ty"
    assert strip_control_keep_sgr("a\x1b]8;;u\x07b") == "a�]8;;u�b"
    assert strip_control_keep_sgr("\x00") == "�"


def test_parse_capabilities():
    assert parse_capabilities('{"capabilities": ["a", "b", 3, "a"]}') == frozenset(
        {"a", "b"}
    )
    assert parse_capabilities("nope") == frozenset()
    assert parse_capabilities("[1]") == frozenset()
    assert parse_capabilities("{}") == frozenset()
    assert parse_capabilities('{"capabilities": null}') == frozenset()


def test_parse_ports():
    assert parse_ports([8080, "3000", {"port": 80}, {"port": "81"}]) == [
        80,
        81,
        3000,
        8080,
    ]
    assert parse_ports([True, "x", None, 0, 65536, 65535, 1, 80, 80]) == [1, 80, 65535]
    assert parse_ports("8080") == []
    assert parse_ports([]) == []
    assert parse_ports(None) == []


def test_codename():
    a = codename("https://slack.example/thread/1")
    assert a == codename("https://slack.example/thread/1")
    adj, noun = a.split("-")
    assert adj in ADJECTIVES and noun in NOUNS
    adj, noun = codename("").split("-")
    assert adj in ADJECTIVES and noun in NOUNS


def test_chain_tip():
    base = {"b": "a", "c": "b", "d": "c"}
    assert chain_tip(base, "a") == "d"
    assert chain_tip(base, "c") == "d"
    assert chain_tip(base, "d") == "d"
    assert chain_tip({}, "x") == "x"
    assert chain_tip({"a": "b", "b": "a"}, "a") == "b"
    assert chain_tip({"x": "a", "y": "a"}, "a") == "x"


def test_stack_order():
    bases = {"b": "a", "c": "b"}
    assert stack_order(["a", "b", "c"], lambda b: bases.get(b, "")) == [
        (2, 0),
        (0, 1),
        (1, 1),
    ]
    assert stack_order(["solo", "x"], lambda b: "") == [(0, 0), (1, 0)]
    assert stack_order([], lambda b: "") == []
    cyc = {"a": "b", "b": "a"}
    assert stack_order(["a", "b"], lambda b: cyc[b]) == [(0, 0), (1, 0)]
