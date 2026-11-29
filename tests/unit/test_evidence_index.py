"""An OCI image index is read for its platform manifests (ADR-018 section 2, ADR-021; L9).

The real index is the one ``ghcr.io`` served for the candidate of build.yml run 46029301799
(``tests/fixtures/registry/ghcr/index.json``): two platform manifests and, for each, the
attestation manifest buildx wrote beside it. The defects are that index with one rule broken.
Expectations are literal.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from gora.domain.evidence import index as module
from gora.domain.evidence.index import Index, platform_manifests
from gora.domain.evidence.provenance import EvidenceError

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "registry" / "ghcr" / "index.json"
AMD64 = "sha256:70287dfb8128158ace293fa9341af2b216a21193fe3215bbe289424ae61cb7f6"
ARM64 = "sha256:92b117f166ad8b0afe37cda790f80dcf421e0e3b50bdab4e6511ba663e1b7ff8"
COMMIT = "b7381742aef72c1d22d9a00bfd62c014f22b38f3"
OTHER = "sha256:" + "ab" * 32


def document() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(FIXTURE.read_bytes())
    return loaded


def refused(data: bytes) -> list[tuple[str, str]]:
    with pytest.raises(EvidenceError) as caught:
        platform_manifests(data)
    return caught.value.problems


def changed(change: Callable[[dict[str, Any]], None]) -> list[tuple[str, str]]:
    edited = document()
    change(edited)
    return refused(json.dumps(edited).encode())


def test_the_real_index_has_two_platform_manifests_in_its_order() -> None:
    assert platform_manifests(FIXTURE.read_bytes()) == Index(
        manifests=(AMD64, ARM64), revision=COMMIT
    )


def test_the_real_index_lists_four_entries_and_two_are_attestation_manifests() -> None:
    entries = document()["manifests"]
    assert len(entries) == 4
    kinds = [entry.get("annotations", {}).get("vnd.docker.reference.type") for entry in entries]
    assert kinds == [None, "attestation-manifest", None, "attestation-manifest"]


def test_an_entry_of_unknown_platform_without_the_annotation_is_a_platform_manifest() -> None:
    edited = document()
    del edited["manifests"][1]["annotations"]
    found = platform_manifests(json.dumps(edited).encode())
    assert found.manifests == (AMD64, edited["manifests"][1]["digest"], ARM64)


def test_an_attestation_manifest_is_not_read_for_anything_else() -> None:
    edited = document()
    edited["manifests"][1]["digest"] = "not a digest"
    del edited["manifests"][1]["platform"]
    assert platform_manifests(json.dumps(edited).encode()).manifests == (AMD64, ARM64)


def test_a_digest_the_index_lists_twice_is_listed_once() -> None:
    edited = document()
    edited["manifests"][2]["digest"] = AMD64
    assert platform_manifests(json.dumps(edited).encode()).manifests == (AMD64,)


def test_the_order_is_the_indexs() -> None:
    edited = document()
    edited["manifests"].reverse()
    assert platform_manifests(json.dumps(edited).encode()).manifests == (ARM64, AMD64)


def test_an_index_without_a_revision_has_the_empty_one() -> None:
    edited = document()
    del edited["annotations"]
    assert platform_manifests(json.dumps(edited).encode()).revision == ""
    edited["annotations"] = {}
    assert platform_manifests(json.dumps(edited).encode()).revision == ""


def test_the_revision_is_what_the_index_carries_not_what_it_should() -> None:
    edited = document()
    edited["annotations"]["org.opencontainers.image.revision"] = "main"
    assert platform_manifests(json.dumps(edited).encode()).revision == "main"


def test_the_constants_are_the_ones_the_registry_serves() -> None:
    entry = document()["manifests"][1]
    assert entry["annotations"] == {
        "vnd.docker.reference.digest": AMD64,
        module.REFERENCE_TYPE: module.ATTESTATION_MANIFEST,
    }
    assert document()["mediaType"] == module.INDEX_MEDIA_TYPE
    assert list(document()["annotations"]) == [module.REVISION]


# --- defects, each by its path and reason ---------------------------------------------------


def _media_type(edited: dict[str, Any]) -> None:
    edited["mediaType"] = "application/vnd.oci.image.manifest.v1+json"


def _no_media_type(edited: dict[str, Any]) -> None:
    del edited["mediaType"]


def _no_manifests(edited: dict[str, Any]) -> None:
    del edited["manifests"]


def _manifests_object(edited: dict[str, Any]) -> None:
    edited["manifests"] = {}


def _no_platform_manifest(edited: dict[str, Any]) -> None:
    edited["manifests"] = [edited["manifests"][1], edited["manifests"][3]]


def _empty(edited: dict[str, Any]) -> None:
    edited["manifests"] = []


def _entry_a_string(edited: dict[str, Any]) -> None:
    edited["manifests"][2] = "sha256:" + "0" * 64


def _entry_annotations(edited: dict[str, Any]) -> None:
    edited["manifests"][0]["annotations"] = ["x"]


def _bad_digest(edited: dict[str, Any]) -> None:
    edited["manifests"][0]["digest"] = "sha256:ABC"


def _no_digest(edited: dict[str, Any]) -> None:
    del edited["manifests"][2]["digest"]


def _digest_number(edited: dict[str, Any]) -> None:
    edited["manifests"][2]["digest"] = 7


def _no_platform(edited: dict[str, Any]) -> None:
    del edited["manifests"][0]["platform"]


def _platform_string(edited: dict[str, Any]) -> None:
    edited["manifests"][0]["platform"] = "linux/amd64"


def _empty_os(edited: dict[str, Any]) -> None:
    edited["manifests"][0]["platform"]["os"] = ""


def _empty_architecture(edited: dict[str, Any]) -> None:
    edited["manifests"][2]["platform"]["architecture"] = ""


def _no_architecture(edited: dict[str, Any]) -> None:
    del edited["manifests"][2]["platform"]["architecture"]


def _os_number(edited: dict[str, Any]) -> None:
    edited["manifests"][0]["platform"]["os"] = 1


def _root_annotations(edited: dict[str, Any]) -> None:
    edited["annotations"] = "x"


def _revision_number(edited: dict[str, Any]) -> None:
    edited["annotations"]["org.opencontainers.image.revision"] = 7


MEDIA = ("mediaType", module.NOT_AN_INDEX)
LISTED = ("manifests", module.NOT_A_LIST)

DEFECTS = [
    pytest.param(_media_type, [MEDIA], id="media-type"),
    pytest.param(_no_media_type, [MEDIA], id="no-media-type"),
    pytest.param(_no_manifests, [LISTED], id="no-manifests"),
    pytest.param(_manifests_object, [LISTED], id="manifests-not-a-list"),
    pytest.param(_empty, [("manifests", module.NO_MANIFEST)], id="empty"),
    pytest.param(
        _no_platform_manifest, [("manifests", module.NO_MANIFEST)], id="only-attestation-manifests"
    ),
    pytest.param(_entry_a_string, [("manifests[2]", module.NOT_OBJECT)], id="entry-not-an-object"),
    pytest.param(
        _entry_annotations,
        [("manifests[0].annotations", module.NOT_OBJECT)],
        id="entry-annotations",
    ),
    pytest.param(_bad_digest, [("manifests[0].digest", module.NOT_A_DIGEST)], id="bad-digest"),
    pytest.param(_no_digest, [("manifests[2].digest", module.NOT_A_DIGEST)], id="no-digest"),
    pytest.param(
        _digest_number, [("manifests[2].digest", module.NOT_A_DIGEST)], id="digest-not-a-string"
    ),
    pytest.param(_no_platform, [("manifests[0].platform", module.NO_PLATFORM)], id="no-platform"),
    pytest.param(
        _platform_string, [("manifests[0].platform", module.NO_PLATFORM)], id="platform-string"
    ),
    pytest.param(_empty_os, [("manifests[0].platform", module.NO_PLATFORM)], id="empty-os"),
    pytest.param(
        _empty_architecture,
        [("manifests[2].platform", module.NO_PLATFORM)],
        id="empty-architecture",
    ),
    pytest.param(
        _no_architecture, [("manifests[2].platform", module.NO_PLATFORM)], id="no-architecture"
    ),
    pytest.param(_os_number, [("manifests[0].platform", module.NO_PLATFORM)], id="os-not-a-string"),
    pytest.param(_root_annotations, [("annotations", module.NOT_OBJECT)], id="annotations"),
    pytest.param(
        _revision_number,
        [("annotations[org.opencontainers.image.revision]", module.NOT_A_STRING)],
        id="revision-not-a-string",
    ),
]


@pytest.mark.parametrize(("change", "found"), DEFECTS)
def test_a_defect_is_refused_by_its_path_and_reason(
    change: Callable[[dict[str, Any]], None], found: list[tuple[str, str]]
) -> None:
    assert changed(change) == found


def test_every_defect_of_an_index_is_listed() -> None:
    edited = document()
    edited["mediaType"] = "x"
    edited["manifests"][0]["digest"] = "x"
    del edited["manifests"][2]["platform"]
    assert refused(json.dumps(edited).encode()) == [
        ("mediaType", module.NOT_AN_INDEX),
        ("manifests[0].digest", module.NOT_A_DIGEST),
        ("manifests[2].platform", module.NO_PLATFORM),
    ]


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"{", id="truncated"),
        pytest.param(b"\xff\xfe", id="not-utf-8"),
        pytest.param(b'{"mediaType": 1, "mediaType": 2}', id="repeated-key"),
        pytest.param(b'{"schemaVersion": NaN}', id="constant"),
        pytest.param(b"[" * 100000, id="deeply-nested"),
    ],
)
def test_bytes_that_are_not_json_are_refused(data: bytes) -> None:
    assert refused(data) == [("", module.NOT_JSON)]


def test_a_document_that_is_not_an_object_is_refused() -> None:
    assert refused(b"[]") == [("", module.NOT_OBJECT)]
    assert refused(b'"index"') == [("", module.NOT_OBJECT)]


def test_a_problem_names_a_path_and_never_a_value() -> None:
    edited = document()
    edited["manifests"][0]["digest"] = "sha256:secret-looking-text"
    problems = refused(json.dumps(edited).encode())
    assert "secret" not in str(EvidenceError(problems))
