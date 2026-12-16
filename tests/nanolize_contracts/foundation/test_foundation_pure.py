from cockpit.lib import codename as cn
from cockpit.lib.brief import repo_and_number
from cockpit.lib.cache import strip_control
from cockpit.lib.cmux import parse_ports
from cockpit.lib.cmux_config import parse_jsonc
from cockpit.lib.git import slugify
from cockpit.lib.stacks import chain_tip


def test_slugify_basic_and_edges():
    assert slugify("Hello, World!") == "hello-world"
    assert slugify("") == ""
    assert slugify("---") == ""
    assert slugify("a" * 40) == "a" * 30
    assert slugify("a" * 29 + " b", max_len=30) == "a" * 29
    assert slugify("abc def", max_len=3) == "abc"
    assert slugify("abcd efg", max_len=4) == "abcd"
    assert slugify("abc def", max_len=4) == "abc"


def test_repo_and_number():
    assert repo_and_number("owner_name__pr-12") == ("owner/name", "12")
    assert repo_and_number("o_my_repo__pr-3") == ("o/my_repo", "3")


def test_strip_control():
    assert strip_control("plain") == "plain"
    assert strip_control("a\x1b]8;;u\x07b") == "a�]8;;u�b"
    assert strip_control("a\nb\x7f") == "a�b�"
    assert strip_control("") == ""


def test_parse_ports():
    assert parse_ports([8080, "3000", {"port": 22}, True, "x", 0, 70000, 8080]) == [22, 3000, 8080]
    assert parse_ports(None) == []
    assert parse_ports("80") == []
    assert parse_ports([]) == []
    assert parse_ports([65535, 65536, 1]) == [1, 65535]


def test_parse_jsonc():
    assert parse_jsonc('{"a": 1}') == {"a": 1}
    assert parse_jsonc("[1]") is None
    assert parse_jsonc("not json") is None
    assert parse_jsonc("{}") == {}


def test_codename_deterministic():
    a = cn.codename("seed")
    assert a == cn.codename("seed")
    adj, noun = a.split("-")
    assert adj in cn.ADJECTIVES and noun in cn.NOUNS
    assert cn.codename("") == cn.codename("")
    assert len({cn.codename(str(i)) for i in range(50)}) > 5


def test_chain_tip():
    assert chain_tip({}, "a") == "a"
    assert chain_tip({"b": "a", "c": "b"}, "a") == "c"
    assert chain_tip({"b": "a", "c": "b"}, "c") == "c"
    assert chain_tip({"b": "a", "a": "b"}, "a") in ("a", "b")
    assert chain_tip({"a": "a"}, "a") == "a"
