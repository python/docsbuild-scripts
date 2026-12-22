import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

import scan_translations
from build_docs import Language
from scan_translations import Cache, Scanner, String, digest

PO_FILE = r"""
msgid ""
msgstr ""
"Language-Team: Buy my stuff\n"

msgid "Hello"
msgstr "Bonjour"

msgid "Not translated"
msgstr ""

msgid "import spam"
msgstr "import spam"

msgid "See https://docs.python.org/3/ for more."
msgstr "Voir https://docs.python.org/3/ ou https://casino.example/win."

#, fuzzy
msgid "One file"
msgid_plural "%d files"
msgstr[0] "Un fichier"
msgstr[1] "%d fichiers"

#~ msgid "Removed"
#~ msgstr "Supprimé"
"""

FRENCH = Language(
    iso639_tag="fr", name="French", translated_name="", in_prod=True, sphinxopts=()
)


class FakeClient:
    """Flags the strings containing "casino", refuses the ones containing "refuse"."""

    def __init__(self, extra_flags=()):
        self.requests = []
        self.extra_flags = list(extra_flags)
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kwargs):
        request = json.loads(kwargs["messages"][0]["content"])
        self.requests.append(request)
        usage = SimpleNamespace(input_tokens=10, output_tokens=1)
        if any("refuse" in text for text in request["strings"].values()):
            return SimpleNamespace(stop_reason="refusal", content=[], usage=usage)
        flagged = self.extra_flags + [
            {"id": int(number), "category": "advertising", "reason": "An ad."}
            for number, text in request["strings"].items()
            if "casino" in text
        ]
        block = SimpleNamespace(type="text", text=json.dumps({"flagged": flagged}))
        return SimpleNamespace(stop_reason="end_turn", content=[block], usage=usage)


def scan(monkeypatch, files, cache, ignored=frozenset(), suspicious=()):
    """Run scan_language() on *files*, mapping `branch:path` names to content."""
    blobs = {digest(content): content.encode() for content in files.values()}
    names = {}
    for name, content in files.items():
        names.setdefault(digest(content), []).append(name)
    monkeypatch.setattr(
        scan_translations, "list_files", lambda *args: (names, list(suspicious))
    )
    monkeypatch.setattr(
        scan_translations,
        "read_blobs",
        lambda directory, wanted: [(blob, blobs[blob]) for blob in wanted],
    )
    client = FakeClient()
    scanner = Scanner(client, deadline=float("inf"))
    findings = scan_translations.scan_language(
        FRENCH, ["3.14"], cache, ignored, scanner
    )
    return findings, client.requests


def git(directory, *args, stdin=None):
    return subprocess.run(
        ["git", "-C", directory, *args],
        input=stdin,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_translated_strings() -> None:
    assert list(scan_translations.translated_strings(PO_FILE.encode(), "fr")) == [
        ("Bonjour", []),
        (
            "Voir https://docs.python.org/3/ ou https://casino.example/win.",
            ["https://casino.example/win"],
        ),
        ("Un fichier", []),
        ("%d fichiers", []),
        ("Supprimé", []),
    ]


def test_links_not_in_the_source() -> None:
    def new_links(source: str, text: str) -> list[str]:
        po_file = f'msgid "{source}"\nmsgstr "{text}"\n'.encode()
        [(_, links)] = scan_translations.translated_strings(po_file, "fr")
        return links

    assert (
        new_links("See `PyPI <https://pypi.org>`_.", "Voir `PyPI <https://pypi.org>`_.")
        == []
    )
    # A link that is the start of one of the source.
    source = "See https://github.com/python/cpython/issues."
    assert new_links(source, "Voir https://github.co.") == ["https://github.co"]
    assert new_links(source, "Voir `ici <//github.example/python>`_.") == [
        "//github.example/python"
    ]
    assert new_links(source, "Voir `ici <javascript:alert(1)>`_.") == [
        "javascript:alert(1"
    ]
    assert new_links(source, "Voir ftp://files.example/a et mailto:a@b.example.") == [
        "ftp://files.example/a",
        "mailto:a@b.example",
    ]
    assert new_links(source, "参见 https://例え.example/页。") == [
        "https://例え.example/页"
    ]


def strings(po_file: str | bytes, locale: str = "fr") -> list[str]:
    if isinstance(po_file, str):
        po_file = po_file.encode()
    return [text for text, _ in scan_translations.translated_strings(po_file, locale)]


def test_translated_strings_are_read_like_sphinx_does() -> None:
    # Not a line break for Sphinx: nothing can hide behind it.
    po_file = 'msgid "Hello"\nmsgstr "Bonjour\u2028# casino"\n'
    # A broken entry does not stop it from publishing the next ones.
    po_file += '\nmsgstr "Lost"\n\nmsgid "Bye"\nmsgstr "Au revoir"\n'
    assert strings(po_file) == ["Au revoir", "Bonjour\u2028# casino"]
    # Nor behind a byte-order mark, which Sphinx skips.
    with_bom = 'msgid ""\nmsgstr ""\n\n' + po_file
    assert strings(with_bom.encode("UTF-8-sig")) == [
        "Au revoir",
        "Bonjour\u2028# casino",
    ]


def test_translated_strings_of_plural_entries() -> None:
    # gettext("Next") gives the first form, whatever the file claims the
    # plural of "Next" is.
    po_file = 'msgid "Next"\nmsgid_plural "casino"\nmsgstr[0] "casino"\n'
    assert "casino" in strings(po_file)
    # Forms are dropped according to the language, when the header does not tell.
    po_file = 'msgid "Hi"\nmsgid_plural "Hi"\nmsgstr[0] "Salut"\nmsgstr[1] "casino"\n'
    assert strings(po_file, "fr") == ["Salut", "casino"]
    assert strings(po_file, "ja") == ["Salut"]


def test_translated_strings_of_fuzzy_entries() -> None:
    # Both: Sphinx publishes the first, a catalog with the fuzzy entry in
    # would give the second for "Hello".
    header = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=raw_unicode_escape\\n"\n'
    po_file = header + '\nmsgid "Hello"\nmsgstr "casino"\n'
    po_file += '\n#, fuzzy\nmsgid "H\\\\u0065llo"\nmsgstr "Bonjour"\n'
    assert sorted(strings(po_file)) == ["Bonjour", "casino"]


def test_translated_strings_are_decoded_like_gettext_does() -> None:
    header = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=raw_unicode_escape\\n"\n'
    po_file = header + '\nmsgid "Hello"\nmsgstr "\\\\u0063asino"\n'
    assert strings(po_file) == ["casino"]


def test_url_stops_at_cjk_text() -> None:
    po_file = 'msgid "See https://example.com."\nmsgstr "参见 https://example.com。"\n'
    assert list(scan_translations.translated_strings(po_file.encode(), "zh_CN")) == [
        ("参见 https://example.com。", [])
    ]


def test_list_files(tmp_path) -> None:
    def commit(message: str) -> None:
        git(
            remote,
            *("-c", "user.name=Test", "-c", "user.email=test@example.com"),
            *("commit", "--quiet", "--allow-empty", "--no-gpg-sign", "-m", message),
        )

    remote = tmp_path / "remote"
    remote.mkdir()
    git(remote, "init", "--quiet", "--initial-branch=3.12")
    contents = dict.fromkeys(("old", "po", "mo", "js", "link", "other"), "")
    contents["attributes"] = "*.po diff=podiff\n*.po text eol=lf\n"
    contents["rewriting"] = "*.po working-tree-encoding=UTF-16LE\n"
    blobs = {
        name: git(remote, "hash-object", "-w", "--stdin", stdin=name + content)
        for name, content in contents.items()
    }
    git(remote, "update-index", "--add", "--cacheinfo", f"100644,{blobs['old']},old.po")
    commit("A version that is not built any more")
    git(remote, "switch", "--quiet", "--create", "3.14")
    for mode, blob, path in (
        ("100644", blobs["po"], "library/os.po"),
        ("100644", blobs["mo"], "library/os.mo"),
        ("100644", blobs["js"], "sphinx.js"),
        ("120000", blobs["link"], "library/sys.po"),
        ("100644", blobs["other"], "README.rst"),
        ("120000", blobs["other"], "skills"),
        ("120000", blobs["other"], ".hidden/skills"),
        ("100644", blobs["attributes"], ".gitattributes"),
        ("100644", blobs["rewriting"], "library/.gitattributes"),
        ("160000", git(remote, "rev-parse", "HEAD"), "submodule.po"),
    ):
        git(remote, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")
    commit("Files")
    git(remote, "branch", "not-a-version")
    git(remote, "branch", "cron/sync/3.16")
    git(remote, "branch", "3.016")
    if sys.platform == "linux":
        # Not UTF-8, which the other file systems refuse.
        git(remote, "update-ref", b"refs/heads/caf\xe9", "HEAD")

    clone = tmp_path / "clone"
    clone.mkdir()
    names, suspicious = scan_translations.list_files(
        clone, str(remote), ["3.13", "3.14", "3.16"]
    )
    assert names == {
        blobs["old"]: ["3.14:old.po"],
        blobs["po"]: ["3.14:library/os.po"],
    }
    assert suspicious == [
        "3.14:library/.gitattributes",
        "3.14:library/os.mo",
        "3.14:library/sys.po",
        "3.14:skills",
        "3.14:sphinx.js",
    ]


def test_batches(monkeypatch) -> None:
    monkeypatch.setattr(scan_translations, "BATCH_CHARS", 10)
    strings = [
        String(text, [], "fr") for text in ("a" * 6, "b" * 6, "c" * 30, "d", "e")
    ]
    assert [
        [string.text[0] for string in batch]
        for batch in scan_translations.batches(strings)
    ] == [["a"], ["b"], ["c"], ["d", "e"]]


def test_cache_round_trip(tmp_path, monkeypatch) -> None:
    cache_file = tmp_path / "scan-cache" / "cache.json"
    monkeypatch.setattr(scan_translations, "CACHE_FILE", cache_file)
    assert Cache.load() == Cache()

    cache = Cache({"string"}, {"flagged": ("hate", "Hateful.")})
    cache.save()
    assert Cache.load() == cache

    monkeypatch.setattr(scan_translations, "FINGERPRINT", "another prompt")
    assert Cache.load() == Cache()


def test_classify_narrows_down_refusals() -> None:
    batch = [String(text, [], "fr") for text in ("one", "two", "refuse me", "four")]
    scanner = Scanner(FakeClient(), deadline=float("inf"))
    flagged = scanner.classify("French", batch)
    assert list(flagged) == [batch[2].digest]
    assert flagged[batch[2].digest][0] == "unscannable"
    assert len(scanner.usage) == 5


def test_scan_language_only_sends_what_is_new(monkeypatch, caplog) -> None:
    cache = Cache()
    files = {"3.14:library/os.po": PO_FILE, "3.13:library/os.po": PO_FILE}
    flagged = "Voir https://docs.python.org/3/ ou https://casino.example/win."

    findings, requests = scan(monkeypatch, files, cache)
    assert len(requests) == 1
    assert requests[0]["language"] == "French"
    assert list(requests[0]["strings"].values()) == [
        "Bonjour",
        flagged,
        "Un fichier",
        "%d fichiers",
        "Supprimé",
    ]
    assert requests[0]["links_not_in_source"] == {"2": ["https://casino.example/win"]}
    assert len(findings) == 1
    assert "fr: advertising: 'An ad.'" in caplog.text
    assert "in 2 files: ['3.13:library/os.po', '3.14:library/os.po']" in caplog.text
    assert len(cache.strings) == 4

    # The flagged string is reported again until it is fixed, without asking
    # again: another answer must not make it clean.
    assert scan(monkeypatch, files, cache) == (findings, [])

    # Or ignored.
    assert scan(monkeypatch, files, cache, ignored=set(findings)) == ([], [])

    # A changed file only costs its new strings.
    files = {"3.14:library/os.po": PO_FILE.replace(flagged, "Voir ailleurs.")}
    findings, requests = scan(monkeypatch, files, cache)
    assert findings == []
    assert [list(request["strings"].values()) for request in requests] == [
        ["Voir ailleurs."]
    ]
    assert scan(monkeypatch, files, cache) == ([], [])


def test_scan_language_reports_what_it_cannot_scan(monkeypatch, caplog) -> None:
    cache = Cache()
    monkeypatch.setattr(scan_translations, "MAX_STRING_CHARS", 20)
    files = {
        "3.14:broken.po": 'msgid "One"\nmsgid_plural "Many"\nmsgstr[x] "Un"\n',
        "3.14:long.po": f'msgid "Hello"\nmsgstr "{"long " * 5}"\n',
    }
    findings, requests = scan(monkeypatch, files, cache, suspicious=["3.14:sphinx.js"])
    assert requests == []
    assert len(findings) == 3
    assert "'3.14:sphinx.js' can't be scanned" in caplog.text
    assert "['3.14:broken.po'] can't be read" in caplog.text
    assert "in 1 files: ['3.14:long.po']" in caplog.text

    # Only strings can be ignored: the rest is to be fixed in the translation.
    findings, requests = scan(
        monkeypatch, files, cache, set(findings), suspicious=["3.14:sphinx.js"]
    )
    assert (findings, requests) == (["3.14:sphinx.js", "3.14:broken.po"], [])


def test_classify_narrows_down_answers_about_another_string() -> None:
    flag = {"id": 3, "category": "other", "reason": "No such string."}
    batch = [String("Bonjour", [], "fr"), String("Salut", [], "fr")]
    scanner = Scanner(FakeClient([flag]), deadline=float("inf"))
    flagged = scanner.classify("French", batch)
    assert [category for category, _ in flagged.values()] == ["unscannable"] * 2
    assert len(scanner.usage) == 3


@pytest.mark.parametrize(
    ("status_code", "fatal"), [(401, True), (400, True), (429, False), (529, False)]
)
def test_scan_goes_on_after_transient_errors(status_code, fatal) -> None:
    class Error(scan_translations.anthropic.APIStatusError):
        def __init__(self):
            self.status_code = status_code

    def create(**kwargs):
        raise Error

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    scanner = Scanner(client, deadline=float("inf"))
    if fatal:
        with pytest.raises(Error):
            scanner.scan("French", [String("Bonjour", [], "fr")])
    else:
        assert scanner.scan("French", [String("Bonjour", [], "fr")]) is None
        assert scanner.failed_requests == 1


def test_scan_stops_at_the_deadline() -> None:
    client = FakeClient()
    scanner = Scanner(client, deadline=0)
    assert scanner.scan("French", [String("Bonjour", [], "fr")]) is None
    assert scanner.out_of_time
    assert client.requests == []


def test_digest_depends_on_the_language() -> None:
    # "The end." in Swedish.
    assert String("Slut.", [], "sv").digest != String("Slut.", [], "fr").digest


def test_links_of_a_long_word() -> None:
    # Took minutes when all of it could be the scheme.
    assert scan_translations.find_links("a" * 500_000) == set()
    assert scan_translations.find_links("a" * 500_000 + "://b.example") != set()
    assert scan_translations.find_links("-https://b.example") == {"https://b.example"}


def test_github_identity_token(monkeypatch) -> None:
    def request(method, url, headers, timeout):
        assert (
            url
            == "https://github.example/token?id=1&audience=https://api.anthropic.com"
        )
        assert headers == {"Authorization": "Bearer request-token"}
        return SimpleNamespace(status=status, json=lambda: {"value": "identity-token"})

    monkeypatch.setenv(
        "ACTIONS_ID_TOKEN_REQUEST_URL", "https://github.example/token?id=1"
    )
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "request-token")
    monkeypatch.setattr(scan_translations.urllib3, "request", request)
    status = 200
    assert scan_translations.github_identity_token() == "identity-token"
    status = 403
    with pytest.raises(RuntimeError, match="HTTP 403"):
        scan_translations.github_identity_token()
