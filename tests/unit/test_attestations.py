"""What GORA reads of a signature statement and of an SBOM statement (ADR-018 section 2,
ADR-027 section 6; TESTING rule 5).

The payloads are the real ones, the statements ``cosign`` and ``syft`` wrote in build.yml run
46029301799, recorded from ``ghcr.io`` in ``tests/fixtures/evidence``: tools GORA does not write,
read by checks GORA does. The defects are a real payload with one rule broken. The real SBOMs are
two megabytes of CycloneDX 1.7, of which these checks read two fields. Expectations are literal.
"""

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gora.domain.evidence import attestations as module
from gora.domain.evidence.attestations import kind, sbom_problems, signature_problems
from gora.domain.evidence.provenance import (
    ANOTHER_DIGEST,
    NOT_JSON,
    NOT_OBJECT,
    NOT_STRING,
    ONE_ENTRY,
    WRONG_STATEMENT_TYPE,
    EvidenceError,
)

EVIDENCE = Path(__file__).resolve().parents[1] / "fixtures" / "evidence"
AMD64 = "sha256:70287dfb8128158ace293fa9341af2b216a21193fe3215bbe289424ae61cb7f6"
ARM64 = "sha256:92b117f166ad8b0afe37cda790f80dcf421e0e3b50bdab4e6511ba663e1b7ff8"
SIGN = "https://sigstore.dev/cosign/sign/v1"
BOM = "https://cyclonedx.org/bom"
PROVENANCE = "https://slsa.dev/provenance/v1"


def payload(name: str) -> bytes:
    envelope = json.loads((EVIDENCE / name).read_bytes())["dsseEnvelope"]
    assert envelope["payloadType"] == "application/vnd.in-toto+json"
    return base64.b64decode(envelope["payload"], validate=True)


SIGNATURE = payload("manifest-amd64-signature.json")
PROVENANCE_PAYLOAD = payload("manifest-amd64-provenance.json")
SBOM_AMD64 = payload("manifest-amd64-sbom.json")
SBOM_ARM64 = payload("manifest-arm64-sbom.json")


def encoded(document: Any) -> bytes:
    return json.dumps(document).encode()


def statement(real: bytes, change: Callable[[dict[str, Any]], None]) -> bytes:
    """``real`` with ``change`` made to its parsed statement, serialised again."""
    document = json.loads(real)
    change(document)
    return encoded(document)


def small_sbom(version: Any = "1.7", **predicate: Any) -> dict[str, Any]:
    """An SBOM statement for ``AMD64`` with the two fields GORA reads, and what is added."""
    return {
        "_type": "https://in-toto.io/Statement/v0.1",
        "predicateType": BOM,
        "subject": [{"name": "x", "digest": {"sha256": AMD64.removeprefix("sha256:")}}],
        "predicate": {"bomFormat": "CycloneDX", "specVersion": version, **predicate},
    }


# --- the real statements -------------------------------------------------------------------


def test_the_real_statements_are_what_the_recording_says() -> None:
    assert json.loads(SIGNATURE)["_type"] == "https://in-toto.io/Statement/v1"
    assert json.loads(PROVENANCE_PAYLOAD)["_type"] == "https://in-toto.io/Statement/v0.1"
    assert json.loads(SBOM_AMD64)["_type"] == "https://in-toto.io/Statement/v0.1"
    sbom = json.loads(SBOM_AMD64)["predicate"]
    assert (sbom["bomFormat"], sbom["specVersion"]) == ("CycloneDX", "1.7")


def test_the_kind_of_each_real_statement_is_its_predicate_type() -> None:
    assert kind(SIGNATURE) == SIGN
    assert kind(PROVENANCE_PAYLOAD) == PROVENANCE
    assert kind(SBOM_AMD64) == BOM
    assert kind(SBOM_ARM64) == BOM


def test_the_real_signature_is_a_signature_of_its_manifest() -> None:
    assert signature_problems(SIGNATURE, AMD64) == []
    assert signature_problems(payload("manifest-arm64-signature.json"), ARM64) == []


def test_the_real_sboms_are_sboms_of_their_manifests_at_the_floor() -> None:
    assert sbom_problems(SBOM_AMD64, AMD64, "1.6") == []
    assert sbom_problems(SBOM_ARM64, ARM64, "1.6") == []
    assert sbom_problems(SBOM_AMD64, AMD64, "1.7") == []


def test_a_real_statement_is_of_its_own_digest_only() -> None:
    other = [("subject[0].digest.sha256", ANOTHER_DIGEST)]
    assert signature_problems(SIGNATURE, ARM64) == other
    assert sbom_problems(SBOM_AMD64, ARM64, "1.6") == other
    assert sbom_problems(SBOM_ARM64, AMD64, "1.6") == other


def test_a_signature_is_not_an_sbom_and_an_sbom_is_not_a_signature() -> None:
    assert signature_problems(SBOM_AMD64, AMD64) == [("predicateType", module.WRONG_SIGNATURE_TYPE)]
    wrong = sbom_problems(SIGNATURE, AMD64, "1.6")
    assert ("predicateType", module.WRONG_SBOM_TYPE) in wrong
    assert ("predicate.bomFormat", module.NOT_CYCLONEDX) in wrong


def test_provenance_is_not_read_here() -> None:
    assert signature_problems(PROVENANCE_PAYLOAD, AMD64) == [
        ("predicateType", module.WRONG_SIGNATURE_TYPE)
    ]


# --- the kind ------------------------------------------------------------------------------


def test_a_statement_of_either_version_has_a_kind() -> None:
    for version in ("v1", "v0.1"):
        data = encoded({"_type": f"https://in-toto.io/Statement/{version}", "predicateType": "x"})
        assert kind(data) == "x"


@pytest.mark.parametrize(
    ("document", "found"),
    [
        pytest.param(
            {"predicateType": "x"}, [("_type", WRONG_STATEMENT_TYPE)], id="no-statement-type"
        ),
        pytest.param(
            {"_type": "https://in-toto.io/Statement/v2", "predicateType": "x"},
            [("_type", WRONG_STATEMENT_TYPE)],
            id="another-statement-type",
        ),
        pytest.param(
            {"_type": ["https://in-toto.io/Statement/v1"], "predicateType": "x"},
            [("_type", WRONG_STATEMENT_TYPE)],
            id="statement-type-a-list",
        ),
        pytest.param(
            {"_type": "https://in-toto.io/Statement/v1"},
            [("predicateType", NOT_STRING)],
            id="no-predicate-type",
        ),
        pytest.param(
            {"_type": "https://in-toto.io/Statement/v1", "predicateType": 1},
            [("predicateType", NOT_STRING)],
            id="predicate-type-a-number",
        ),
        pytest.param({}, [("_type", WRONG_STATEMENT_TYPE), ("predicateType", NOT_STRING)], id="{}"),
    ],
)
def test_a_payload_that_is_no_statement_has_no_kind(
    document: dict[str, Any], found: list[tuple[str, str]]
) -> None:
    with pytest.raises(EvidenceError) as caught:
        kind(encoded(document))
    assert caught.value.problems == found


@pytest.mark.parametrize(
    ("data", "found"),
    [
        pytest.param(b"", [("", NOT_JSON)], id="empty"),
        pytest.param(b"\xff", [("", NOT_JSON)], id="not-utf-8"),
        pytest.param(b'{"a": 1, "a": 2}', [("", NOT_JSON)], id="repeated-key"),
        pytest.param(b'{"a": Infinity}', [("", NOT_JSON)], id="constant"),
        pytest.param(b"[" * 100000, [("", NOT_JSON)], id="deeply-nested"),
        pytest.param(b"[]", [("", NOT_OBJECT)], id="array"),
    ],
)
def test_every_check_refuses_what_is_not_a_json_object(
    data: bytes, found: list[tuple[str, str]]
) -> None:
    with pytest.raises(EvidenceError) as caught:
        kind(data)
    assert caught.value.problems == found
    assert signature_problems(data, AMD64) == found
    assert sbom_problems(data, AMD64, "1.6") == found


# --- a signature statement -----------------------------------------------------------------


def test_a_signature_names_one_subject() -> None:
    gone = statement(SIGNATURE, lambda d: d.pop("subject"))
    two = statement(SIGNATURE, lambda d: d["subject"].append(d["subject"][0]))
    none = statement(SIGNATURE, lambda d: d.update(subject=[]))
    scalar = statement(SIGNATURE, lambda d: d.update(subject="x"))
    for data in (gone, two, none, scalar):
        assert signature_problems(data, AMD64) == [("subject", ONE_ENTRY)]


@pytest.mark.parametrize(
    "subject",
    [
        pytest.param("x", id="string"),
        pytest.param({}, id="no-digest"),
        pytest.param({"digest": "x"}, id="digest-a-string"),
        pytest.param({"digest": {}}, id="no-sha256"),
        pytest.param({"digest": {"sha512": "ab"}}, id="another-algorithm"),
        pytest.param({"digest": {"sha256": 1}}, id="sha256-a-number"),
        pytest.param({"digest": {"sha256": "ab" * 32}}, id="another-sha256"),
        pytest.param({"digest": {"sha256": AMD64}}, id="the-digest-with-its-prefix"),
    ],
)
def test_a_signature_subject_is_the_digest(subject: Any) -> None:
    data = statement(SIGNATURE, lambda d: d.update(subject=[subject]))
    assert signature_problems(data, AMD64) == [("subject[0].digest.sha256", ANOTHER_DIGEST)]


def test_a_signature_reads_nothing_else() -> None:
    def add(document: dict[str, Any]) -> None:
        document["predicate"] = {"anything": [1, 2, 3]}
        document["subject"][0]["name"] = "ghcr.io/gora-tools/gora"
        document["subject"][0]["digest"]["sha512"] = "x"
        document["extra"] = True

    assert signature_problems(statement(SIGNATURE, add), AMD64) == []


def test_a_signature_of_the_other_statement_version_counts() -> None:
    data = statement(SIGNATURE, lambda d: d.update(_type="https://in-toto.io/Statement/v0.1"))
    assert signature_problems(data, AMD64) == []


def test_every_problem_of_a_signature_is_listed() -> None:
    data = statement(SIGNATURE, lambda d: d.update(predicateType=BOM, subject=[]))
    assert signature_problems(data, AMD64) == [
        ("predicateType", module.WRONG_SIGNATURE_TYPE),
        ("subject", ONE_ENTRY),
    ]


# --- an SBOM statement ---------------------------------------------------------------------


def test_the_minimal_sbom_is_enough() -> None:
    assert sbom_problems(encoded(small_sbom()), AMD64, "1.6") == []


@pytest.mark.parametrize(
    ("version", "floor", "ok"),
    [
        ("1.6", "1.6", True),
        ("1.7", "1.6", True),
        ("1.10", "1.6", True),
        ("1.10", "1.10", True),
        ("2.0", "1.10", True),
        ("11.0", "1.6", True),
        ("1.5", "1.6", False),
        ("1.6", "1.7", False),
        ("1.6", "1.10", False),
        ("1.9", "1.10", False),
        ("1.9", "2.0", False),
        ("1.0", "1.6", False),
    ],
)
def test_the_version_is_compared_as_numbers(version: str, floor: str, ok: bool) -> None:
    found = sbom_problems(encoded(small_sbom(version)), AMD64, floor)
    assert found == ([] if ok else [("predicate.specVersion", module.BELOW_FLOOR)])


@pytest.mark.parametrize(
    "version",
    [
        "1",
        "1.",
        ".6",
        "1.6.1",
        "1.06",
        "01.6",
        "v1.6",
        "1.6 ",
        "1.6\n",
        "",
        "1,6",
        "1.7-rc",
        "x" * 80,
        1.6,
        None,
        ["1", "6"],
        {"major": 1},
    ],
)
def test_a_version_that_is_not_major_minor_is_refused(version: Any) -> None:
    found = sbom_problems(encoded(small_sbom(version)), AMD64, "1.6")
    assert found == [("predicate.specVersion", module.NOT_A_VERSION)]


def test_a_version_that_is_missing_is_refused() -> None:
    data = small_sbom()
    del data["predicate"]["specVersion"]
    assert sbom_problems(encoded(data), AMD64, "1.6") == [
        ("predicate.specVersion", module.NOT_A_VERSION)
    ]


@pytest.mark.parametrize("bom_format", ["cyclonedx", "SPDX", "", None, 1, ["CycloneDX"]])
def test_the_format_is_exactly_cyclonedx(bom_format: Any) -> None:
    data = small_sbom(bomFormat=bom_format)
    assert sbom_problems(encoded(data), AMD64, "1.6") == [
        ("predicate.bomFormat", module.NOT_CYCLONEDX)
    ]


def test_a_missing_format_is_refused() -> None:
    data = small_sbom()
    del data["predicate"]["bomFormat"]
    assert sbom_problems(encoded(data), AMD64, "1.6") == [
        ("predicate.bomFormat", module.NOT_CYCLONEDX)
    ]


@pytest.mark.parametrize("predicate", [None, "x", [], 1])
def test_a_predicate_that_is_no_object_is_refused(predicate: Any) -> None:
    data = small_sbom()
    data["predicate"] = predicate
    assert sbom_problems(encoded(data), AMD64, "1.6") == [("predicate", NOT_OBJECT)]


def test_an_sbom_has_a_predicate() -> None:
    data = small_sbom()
    del data["predicate"]
    assert sbom_problems(encoded(data), AMD64, "1.6") == [("predicate", NOT_OBJECT)]


def test_an_sbom_names_one_subject_whose_sha256_is_the_digest() -> None:
    two = small_sbom()
    two["subject"].append(two["subject"][0])
    assert sbom_problems(encoded(two), AMD64, "1.6") == [("subject", ONE_ENTRY)]
    other = small_sbom()
    other["subject"][0]["digest"]["sha256"] = "ab" * 32
    assert sbom_problems(encoded(other), AMD64, "1.6") == [
        ("subject[0].digest.sha256", ANOTHER_DIGEST)
    ]


def test_an_sbom_reads_no_other_field() -> None:
    data = small_sbom(components=[{"name": "x"}], metadata={"timestamp": 1}, anything=None)
    data["extra"] = {"x": 1}
    data["subject"][0]["annotations"] = {"a": "b"}
    assert sbom_problems(encoded(data), AMD64, "1.6") == []


def test_a_version_newer_than_gora_knows_passes() -> None:
    assert sbom_problems(encoded(small_sbom("1.99")), AMD64, "1.6") == []
    assert sbom_problems(encoded(small_sbom("9.0")), AMD64, "1.6") == []


def test_every_problem_of_an_sbom_is_listed() -> None:
    data = small_sbom("1.2", bomFormat="SPDX")
    data["predicateType"] = SIGN
    data["subject"] = []
    assert sbom_problems(encoded(data), AMD64, "1.6") == [
        ("predicateType", module.WRONG_SBOM_TYPE),
        ("subject", ONE_ENTRY),
        ("predicate.bomFormat", module.NOT_CYCLONEDX),
        ("predicate.specVersion", module.BELOW_FLOOR),
    ]


@pytest.mark.parametrize("floor", ["1.5", "1", "1.06", "x", "", "1.6.0", "01.6", "1.6 "])
def test_a_floor_outside_the_policy_grammar_is_the_callers_error(floor: str) -> None:
    with pytest.raises(ValueError, match="floor"):
        sbom_problems(encoded(small_sbom()), AMD64, floor)


def test_a_floor_of_two_digits_in_the_minor_is_read_as_a_number() -> None:
    assert sbom_problems(encoded(small_sbom("1.10")), AMD64, "1.10") == []
