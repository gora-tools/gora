"""The registry adapter on GHCR, on answers recorded from GHCR (ADR-006, the Registry Adapter).

The fixtures in ``tests/fixtures/registry/ghcr`` are what ``ghcr.io`` answered for the image
index of run 46029301799 of ``ghcr.io/gora-tools/gora``,
``sha256:2001a74729cdbfcde78bc50c216cce4783966fa56f618416ee8fb0770389c7d7``, recorded on
2026-11-27 anonymously by the control plane, each body checked against its digest.
``recorded.json`` lists each one's request path, status, content type, digest and size. A blob
is recorded as its redirect's status and host only: the ``Location`` is a signed link that
expires and is not recorded, so the test's own is synthetic, of the measured shape, on the
storage host.

The suite is offline (TESTING rule 6): the answers are served through ``mock_transport``, as
streams, byte for byte, with the content types recorded.

The registry tag's writer, ``GhcrTagger``, runs on answers of the shape the OCI distribution
specification and the Docker registry token protocol give (``Ghcr``): GHCR's write cannot be
recorded without a write. Every token-shaped value here has the ``ghs_-`` form no scan reads.
"""

import base64
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest

from gora.adapters import egress
from gora.adapters.ghcr import GhcrRegistry, GhcrTagger
from gora.adapters.ghcr.adapter import MAX_REFERRERS
from gora.adapters.github._http import NOT_BEARER, NOT_INSTALLATION
from gora.adapters.registries import (
    NO_REGISTRY_TOKEN,
    REGISTRIES,
    REGISTRY_TAGGERS,
    check_image,
    registry,
    registry_tagger,
)
from gora.config.settings import Settings
from gora.services.ports.registry import TAG_MOVED, RegistryError, RegistryTagMovedError
from tests.audit_fakes import mock_transport
from tests.registration_fakes import Recorder

FIXTURES = Path(__file__).parent.parent / "fixtures" / "registry" / "ghcr"
IMAGE = "ghcr.io/gora-tools/gora"
PATH = "gora-tools/gora"
INDEX = "sha256:2001a74729cdbfcde78bc50c216cce4783966fa56f618416ee8fb0770389c7d7"
FALLBACK_TAG = "sha256-2001a74729cdbfcde78bc50c216cce4783966fa56f618416ee8fb0770389c7d7"
OTHER = "sha256:" + "ab" * 32
STORAGE = "pkg-containers.githubusercontent.com"
SERVED = "fake-sentinel-registry-1"  # made up, in no shape the scan reads (test_egress_echo.py)
BUNDLE = "application/vnd.dev.sigstore.bundle.v0.3+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"

INDEX_BYTES = (FIXTURES / "index.json").read_bytes()
BUNDLE_1 = (FIXTURES / "bundle-1.json").read_bytes()
BUNDLE_2 = (FIXTURES / "bundle-2.json").read_bytes()
RECORDED = json.loads((FIXTURES / "recorded.json").read_text(encoding="utf-8"))


def _sha(body: bytes) -> str:
    return f"sha256:{hashlib.sha256(body).hexdigest()}"


class Answer:
    """What a fake host answers for a path: a status, a content type and a body."""

    def __init__(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.body, self.content_type, self.status = body, content_type, status


class Fake:
    """GHCR and its storage host, as recorded, and every request they receive.

    ``manifests`` is keyed by the reference asked (a digest, or the fallback tag), ``blobs`` by
    the blob's digest. A blob's path answers ``307`` with a synthetic ``Location`` on the
    storage host, which serves the bytes.
    """

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.token_status = 200
        self.fault: Callable[[httpx2.Request], bool] | None = None  # fails one request, once
        self.manifests: dict[str, Answer] = {}
        self.blobs: dict[str, bytes] = {}
        for entry in RECORDED:
            if "file" not in entry:
                continue
            body = (FIXTURES / entry["file"]).read_bytes()
            kind = entry["content_type"]
            if entry["path"].startswith("/v2/gora-tools/gora/manifests/"):
                self.manifests[entry["path"].rpartition("/")[2]] = Answer(body, kind)
            else:
                self.blobs[entry["digest"]] = body

    def transport(self) -> httpx2.MockTransport:
        return mock_transport(self._answer)

    def hosts(self) -> list[str]:
        return [request.url.host for request in self.requests]

    def replace_artifact(self, n: int, change: Callable[[dict[str, Any]], None]) -> str:
        """Artifact ``n`` (1 or 2) with ``change`` applied, in the place of the recorded one, and
        the fallback index pointing at it by its new digest. The new digest is returned."""
        artifact = (FIXTURES / f"artifact-{n}.json").read_bytes()
        old = _sha(artifact)
        manifest = json.loads(artifact)
        change(manifest)
        body = json.dumps(manifest).encode()
        new = _sha(body)
        del self.manifests[old]
        self.manifests[new] = Answer(body, OCI_MANIFEST)
        self._repoint(old, new)
        return new

    def _repoint(self, old: str, new: str) -> None:
        listed = self.manifests[FALLBACK_TAG]
        self.manifests[FALLBACK_TAG] = Answer(
            listed.body.replace(old.encode(), new.encode()), listed.content_type
        )

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.fault is not None and self.fault(request):
            self.fault = None  # the first request of its kind fails, and only that one
            raise httpx2.ReadTimeout("timed out")
        path = request.url.path
        if request.url.host == STORAGE:
            body = self.blobs[path.rpartition("/")[2]]
            return httpx2.Response(
                200, content=body, headers={"Content-Type": "application/octet-stream"}
            )
        assert request.url.host == "ghcr.io", f"a request to {request.url.host}"
        if path == "/token":
            if self.token_status != 200:
                return httpx2.Response(self.token_status, json={"errors": [{"code": "DENIED"}]})
            return httpx2.Response(200, json={"token": SERVED})
        prefix = f"/v2/{PATH}/"
        reference = path.removeprefix(prefix + "manifests/")
        if path.startswith(prefix + "manifests/"):
            answer = self.manifests.get(reference)
            if answer is None:
                return httpx2.Response(404, json={"errors": [{"code": "MANIFEST_UNKNOWN"}]})
            headers = {"Content-Type": answer.content_type}
            return httpx2.Response(answer.status, content=answer.body, headers=headers)
        digest = path.removeprefix(prefix + "blobs/")
        assert path.startswith(prefix + "blobs/") and digest in self.blobs, f"asked {path}"
        # GHCR's measured shape: a path ``/ghcr1/blobs/<digest>`` and a query of percent-encoded
        # parameters, here made up.
        location = f"https://{STORAGE}/ghcr1/blobs/{digest}?made-up=1&expires=2&signature=x3%2By%3D"
        return httpx2.Response(307, headers={"Location": location})


def adapter(fake: Fake) -> GhcrRegistry:
    return GhcrRegistry(PATH, transport=fake.transport())


def refusal(fake: Fake, call: Callable[[GhcrRegistry], object]) -> str:
    with pytest.raises(RegistryError) as info:
        call(adapter(fake))
    return str(info.value)


# --- the recorded answers -----------------------------------------------------------------------


def test_the_manifest_of_the_index_is_the_bytes_ghcr_answered() -> None:
    assert adapter(Fake()).manifest(INDEX) == INDEX_BYTES


def test_the_bundles_of_the_index_are_the_two_recorded_ones_in_the_indexs_order() -> None:
    assert adapter(Fake()).bundles(INDEX) == (BUNDLE_1, BUNDLE_2)


def test_the_recorded_answers_are_what_the_digests_say() -> None:
    """Calibration: the fixtures hash to the digests ``recorded.json`` lists, so a refusal below
    is the adapter's and not a fixture's."""
    for entry in RECORDED:
        if "file" in entry:
            assert _sha((FIXTURES / entry["file"]).read_bytes()) == entry["digest"]
            assert len((FIXTURES / entry["file"]).read_bytes()) == entry["size"]
    assert _sha(INDEX_BYTES) == INDEX


# --- where requests go, and what they carry -----------------------------------------------------


def test_every_request_goes_to_ghcr_or_storage_and_the_token_is_asked_first_and_once() -> None:
    fake = Fake()
    reader = adapter(fake)

    reader.bundles(INDEX)
    reader.manifest(INDEX)

    assert set(fake.hosts()) == {"ghcr.io", STORAGE}
    paths = [request.url.path for request in fake.requests]
    assert paths[0] == "/token"
    assert paths.count("/token") == 1
    token = fake.requests[0]
    assert dict(token.url.params) == {"scope": f"repository:{PATH}:pull", "service": "ghcr.io"}
    assert "authorization" not in token.headers


def test_the_token_goes_to_ghcr_only() -> None:
    fake = Fake()

    adapter(fake).bundles(INDEX)

    for request in fake.requests[1:]:
        if request.url.host == "ghcr.io":
            assert request.headers["authorization"] == f"Bearer {SERVED}"
        else:
            assert "authorization" not in request.headers
    assert fake.hosts().count(STORAGE) == 2  # one for each bundle


def test_a_blob_is_fetched_from_the_location_ghcr_gave_and_no_header_of_the_first_request() -> None:
    fake = Fake()

    adapter(fake).bundles(INDEX)

    blob = next(request for request in fake.requests if request.url.host == STORAGE)
    assert blob.url.path == f"/ghcr1/blobs/{_sha(BUNDLE_1)}"
    assert blob.url.query.startswith(b"made-up=1&")
    # The measured shape, percent-encoding included, is written as it is sent, so it is followed
    # byte for byte.
    assert blob.url.query.endswith(b"&signature=x3%2By%3D")
    assert "authorization" not in blob.headers


# --- what is refused ----------------------------------------------------------------------------


def test_a_manifest_that_does_not_hash_to_the_digest_asked_is_refused() -> None:
    fake = Fake()
    fake.manifests[INDEX] = Answer(INDEX_BYTES + b" ", OCI_INDEX)

    assert "does not hash to the digest asked" in refusal(fake, lambda r: r.manifest(INDEX))


@pytest.mark.parametrize("media", ["application/json", "text/html", ""])
def test_a_content_type_that_is_not_an_oci_index_or_manifest_is_refused(media: str) -> None:
    fake = Fake()
    fake.manifests[INDEX] = Answer(INDEX_BYTES, media)

    assert "not an OCI image index or an OCI image manifest" in refusal(
        fake, lambda r: r.manifest(INDEX)
    )


def test_a_media_type_that_is_not_an_oci_index_or_manifest_is_refused() -> None:
    body = json.dumps(
        {"schemaVersion": 2, "mediaType": "application/vnd.docker.distribution.manifest.v2+json"}
    ).encode()
    fake = Fake()
    fake.manifests[_sha(body)] = Answer(body, OCI_MANIFEST)

    assert "not an OCI image index or an OCI image manifest" in refusal(
        fake, lambda r: r.manifest(_sha(body))
    )


def test_a_content_type_and_a_media_type_that_differ_are_refused() -> None:
    fake = Fake()
    fake.manifests[INDEX] = Answer(INDEX_BYTES, OCI_MANIFEST)  # the body says it is an index

    assert "the Content-Type and the mediaType differ" in refusal(fake, lambda r: r.manifest(INDEX))


def test_a_fallback_index_over_the_cap_is_refused() -> None:
    entries = [
        {"mediaType": OCI_MANIFEST, "size": 1, "digest": OTHER, "artifactType": BUNDLE}
        for _ in range(MAX_REFERRERS + 1)
    ]
    fake = Fake()
    fake.manifests[FALLBACK_TAG] = Answer(
        json.dumps({"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": entries}).encode(),
        OCI_INDEX,
    )

    message = refusal(fake, lambda r: r.bundles(INDEX))

    assert f"more than {MAX_REFERRERS} entries" in message
    assert INDEX in message


def test_a_fallback_index_of_exactly_the_cap_is_read() -> None:
    """Calibration: the cap refuses one entry more, and only that. The entries are of another
    type, so none is fetched and the index holds no bundle."""
    entries = [
        {"mediaType": OCI_MANIFEST, "size": 1, "digest": OTHER, "artifactType": "x/y"}
    ] * MAX_REFERRERS
    fake = Fake()
    fake.manifests[FALLBACK_TAG] = Answer(
        json.dumps({"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": entries}).encode(),
        OCI_INDEX,
    )

    assert "holds no bundle" in refusal(fake, lambda r: r.bundles(INDEX))


def test_an_artifact_manifest_that_does_not_hash_to_its_entrys_digest_is_refused() -> None:
    fake = Fake()
    original = fake.manifests[
        "sha256:1c522e75d8611823d33103fa17a30a376daa3936c9d84d8aa54f167e92aaa5d0"
    ]
    fake.manifests[_sha(original.body)] = Answer(original.body + b" ", OCI_MANIFEST)

    assert "does not hash to the digest asked" in refusal(fake, lambda r: r.bundles(INDEX))


def test_an_artifact_manifest_whose_subject_is_another_digest_is_refused() -> None:
    fake = Fake()
    fake.replace_artifact(1, lambda m: m["subject"].update(digest=OTHER))

    assert "subject is not the digest asked" in refusal(fake, lambda r: r.bundles(INDEX))


@pytest.mark.parametrize(
    "change",
    [
        lambda c: c.update(mediaType="application/vnd.oci.image.config.v1+json"),
        lambda c: c.update(digest=OTHER),
        lambda c: c.update(size=3),
    ],
    ids=["media type", "digest", "size"],
)
def test_an_artifact_whose_config_is_not_the_oci_empty_descriptor_is_refused(
    change: Callable[[dict[str, Any]], None],
) -> None:
    fake = Fake()
    fake.replace_artifact(1, lambda m: change(m["config"]))

    assert "config is not the OCI empty descriptor" in refusal(fake, lambda r: r.bundles(INDEX))


def test_the_artifact_type_ghcr_adds_to_the_config_is_ignored() -> None:
    """Calibration: the recorded config carries an ``artifactType``, and the recorded answers
    are read."""
    config = json.loads((FIXTURES / "artifact-1.json").read_bytes())["config"]

    assert "artifactType" in config
    assert adapter(Fake()).bundles(INDEX) == (BUNDLE_1, BUNDLE_2)


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.update(layers=[]),
        lambda m: m.update(layers=m["layers"] * 2),
        lambda m: m["layers"][0].update(mediaType="application/octet-stream"),
    ],
    ids=["no layer", "two layers", "a layer of another type"],
)
def test_an_artifact_without_exactly_one_layer_of_the_bundle_type_is_refused(
    change: Callable[[dict[str, Any]], None],
) -> None:
    fake = Fake()
    fake.replace_artifact(1, change)

    assert "exactly one layer of the bundle's type" in refusal(fake, lambda r: r.bundles(INDEX))


def test_a_blob_that_does_not_hash_to_its_digest_is_refused() -> None:
    fake = Fake()
    fake.blobs[_sha(BUNDLE_1)] = BUNDLE_1[:-1] + b" "

    assert "does not hash to its digest" in refusal(fake, lambda r: r.bundles(INDEX))


def test_a_blob_that_does_not_have_its_descriptors_size_is_refused() -> None:
    fake = Fake()
    fake.replace_artifact(1, lambda m: m["layers"][0].update(size=len(BUNDLE_1) + 1))

    assert "does not have its descriptor's size" in refusal(fake, lambda r: r.bundles(INDEX))


def test_a_fallback_tag_that_answers_404_is_an_error_that_names_the_digest() -> None:
    fake = Fake()
    del fake.manifests[FALLBACK_TAG]

    message = refusal(fake, lambda r: r.bundles(INDEX))

    assert INDEX in message
    assert "404" in message


def test_a_fallback_index_with_no_entry_of_the_bundle_type_is_an_error_not_an_empty_answer() -> (
    None
):
    fake = Fake()
    listed = fake.manifests[FALLBACK_TAG]
    fake.manifests[FALLBACK_TAG] = Answer(
        listed.body.replace(BUNDLE.encode(), b"x/y"), listed.content_type
    )

    message = refusal(fake, lambda r: r.bundles(INDEX))

    assert INDEX in message
    assert "holds no bundle" in message


def test_an_entry_of_another_artifact_type_is_ignored_and_not_fetched() -> None:
    fake = Fake()
    listed = json.loads(fake.manifests[FALLBACK_TAG].body)
    ignored = {"mediaType": OCI_MANIFEST, "size": 9, "digest": OTHER, "artifactType": "text/x-sbom"}
    listed["manifests"].insert(1, ignored)
    fake.manifests[FALLBACK_TAG] = Answer(json.dumps(listed).encode(), OCI_INDEX)

    assert adapter(fake).bundles(INDEX) == (BUNDLE_1, BUNDLE_2)
    assert all(OTHER not in str(request.url) for request in fake.requests)


NOT_PUBLIC_WORDS = "the package is not public; GORA reads public packages only"
NO_PACKAGE_WORDS = "no public package of that name"


def test_a_token_endpoint_that_answers_401_says_the_package_is_not_public() -> None:
    fake = Fake()
    fake.token_status = 401

    message = refusal(fake, lambda r: r.manifest(INDEX))

    assert message.startswith("GET /token -> 401")
    assert message.endswith(" (the package is not public; GORA reads public packages only)")
    assert NO_PACKAGE_WORDS not in message
    assert fake.hosts() == ["ghcr.io"]


def test_a_token_endpoint_that_answers_403_says_there_is_no_public_package_of_that_name() -> None:
    fake = Fake()
    fake.token_status = 403

    message = refusal(fake, lambda r: r.manifest(INDEX))

    assert message.startswith("GET /token -> 403")
    assert message.endswith(" (no public package of that name)")
    assert NOT_PUBLIC_WORDS not in message
    assert "public packages only" not in message
    assert fake.hosts() == ["ghcr.io"]


def test_a_token_endpoint_that_fails_otherwise_does_not_say_public_packages_only() -> None:
    fake = Fake()
    fake.token_status = 500

    message = refusal(fake, lambda r: r.manifest(INDEX))

    assert "public packages" not in message
    assert NO_PACKAGE_WORDS not in message


@pytest.mark.parametrize("status", [401, 403])
def test_a_manifest_request_refused_after_the_token_carries_neither_wording(status: int) -> None:
    """The words are the token request's alone: a 401 or a 403 of a manifest, with the token
    served, need not mean a private package."""
    fake = Fake()
    fake.manifests[INDEX] = Answer(b"{}", OCI_INDEX, status=status)

    message = refusal(fake, lambda r: r.manifest(INDEX))

    assert message.startswith(f"GET /v2/{PATH}/manifests/{INDEX} -> {status}")
    assert NOT_PUBLIC_WORDS not in message
    assert NO_PACKAGE_WORDS not in message
    assert "public" not in message


@pytest.mark.parametrize("token", ["", "has space", "x" * 5000, None, 7])
def test_a_token_that_is_not_a_bearer_token_is_refused_and_not_shown(token: object) -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"token": token})

    reader = GhcrRegistry(PATH, transport=mock_transport(answer))

    with pytest.raises(RegistryError) as info:
        reader.manifest(INDEX)

    assert "not an object with a token that is a Bearer token" in str(info.value)
    if isinstance(token, str) and token:
        assert token not in str(info.value)


# --- a read that fails once is asked again ------------------------------------------------------

ARTIFACT_1 = _sha((FIXTURES / "artifact-1.json").read_bytes())

# The five requests of the adapter, each as the test that fails it once names it.
REQUESTS: dict[str, Callable[[httpx2.Request], bool]] = {
    "the token": lambda request: request.url.path == "/token",
    "a manifest by digest": lambda request: request.url.path.endswith(f"/manifests/{INDEX}"),
    "the fallback index": lambda request: request.url.path.endswith(f"/manifests/{FALLBACK_TAG}"),
    "an artifact manifest": lambda request: request.url.path.endswith(f"/manifests/{ARTIFACT_1}"),
    "a blob on the storage host": lambda request: request.url.host == STORAGE,
}


@pytest.mark.parametrize("kind", REQUESTS)
def test_a_read_that_times_out_once_is_asked_again(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one request of ``kind`` that fails, with a ``ReadTimeout``, is sent again, and the read
    returns the recorded bytes. Calibration: the same read with no fault sends one request fewer
    of that kind, and takes no pause."""
    pauses: list[float] = []
    monkeypatch.setattr(egress, "_sleep", pauses.append)
    match = REQUESTS[kind]
    if kind == "a manifest by digest":
        read: Callable[[GhcrRegistry], object] = lambda reader: reader.manifest(INDEX)  # noqa: E731
        recorded: object = INDEX_BYTES
    else:
        read = lambda reader: reader.bundles(INDEX)  # noqa: E731
        recorded = (BUNDLE_1, BUNDLE_2)
    calm = Fake()
    read(adapter(calm))
    asked = sum(match(request) for request in calm.requests)
    assert asked > 0  # the request is one the read makes

    fake = Fake()
    fake.fault = match
    assert read(adapter(fake)) == recorded

    assert fake.fault is None  # it fired
    assert sum(match(request) for request in fake.requests) == asked + 1
    assert pauses == [1.0]


def test_a_read_that_keeps_timing_out_is_an_error_that_names_the_three_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(egress, "_sleep", lambda seconds: None)

    def always(request: httpx2.Request) -> bool:
        return request.url.path.endswith(f"/manifests/{INDEX}")

    class Stuck(Fake):
        def _answer(self, request: httpx2.Request) -> httpx2.Response:
            if always(request):
                self.requests.append(request)
                raise httpx2.ReadTimeout("timed out")
            return super()._answer(request)

    fake = Stuck()

    message = refusal(fake, lambda reader: reader.manifest(INDEX))

    assert message == f"GET /v2/{PATH}/manifests/{INDEX} failed: ReadTimeout (after 3 attempts)"
    assert sum(always(request) for request in fake.requests) == 3


# --- what a caller got wrong, before any request -----------------------------------------------


def _no_request(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError("a request was sent")


@pytest.mark.parametrize(
    "digest", ["", "sha256:abc", "sha256:" + "A" * 64, "md5:" + "a" * 32, INDEX + "\n"]
)
def test_a_digest_outside_the_grammar_is_a_value_error_before_any_request(digest: str) -> None:
    reader = GhcrRegistry(PATH, transport=mock_transport(_no_request))

    with pytest.raises(ValueError, match="digest"):
        reader.manifest(digest)
    with pytest.raises(ValueError, match="digest"):
        reader.bundles(digest)


@pytest.mark.parametrize(
    "image", ["quay.io/gora-tools/gora", "docker.io/library/alpine", "localhost:5000/a/b"]
)
def test_an_image_on_another_registry_is_a_value_error_that_names_its_host(image: str) -> None:
    host = image.partition("/")[0]

    with pytest.raises(ValueError) as info:
        registry(image, transport=mock_transport(_no_request))

    assert str(info.value) == f"no adapter reads the registry {host}"
    with pytest.raises(ValueError, match="no adapter reads the registry"):
        check_image(image)


@pytest.mark.parametrize(
    "image",
    [
        "",
        "gora-tools/gora",
        "ghcr.io",
        "ghcr.io/Gora/UPPER",
        "ghcr.io/gora:tag",
        f"ghcr.io/a@{INDEX}",
    ],
)
def test_an_image_outside_the_grammar_is_a_value_error_before_any_request(image: str) -> None:
    with pytest.raises(ValueError, match="image must be"):
        registry(image, transport=mock_transport(_no_request))


def test_an_image_whose_host_holds_a_bidirectional_control_is_refused_by_the_grammar() -> None:
    """U+202E, built with ``chr`` so that no source file holds it: ``IMAGE`` refuses the name
    before a registry is looked up, and the message does not hold the character."""
    override = chr(0x202E)
    with pytest.raises(ValueError, match="image must be") as info:
        check_image(f"ghcr.io{override}/x/y")

    assert override not in str(info.value)


def test_a_repository_outside_the_grammar_is_a_value_error() -> None:
    with pytest.raises(ValueError, match="GHCR repository"):
        GhcrRegistry("Gora/UPPER", transport=mock_transport(_no_request))


def test_ghcr_is_the_one_registry_and_its_entry_is_the_adapter() -> None:
    assert list(REGISTRIES) == ["ghcr.io"]
    assert isinstance(registry(IMAGE, transport=Fake().transport()), GhcrRegistry)
    check_image(IMAGE)


# --- the registry tag: GhcrTagger ---------------------------------------------------------------
#
# GHCR's write cannot be recorded without a write, so the answers are of the shape the OCI
# distribution specification and the Docker registry token protocol give, served offline.

TAGGER_SENTINEL = "ghs_-fake-sentinel-registry-tagger-1"  # the ``ghs_-`` form no scan reads
PUSH_SERVED = "fake-sentinel-registry-push-1"  # the token GHCR answers, in no token's shape
VERSION = "0.2.3-rc"
MOVED_BODY = INDEX_BYTES + b"\n"  # another index: it hashes to another digest
NO_HEADER = "no Docker-Content-Digest"


class Ghcr:
    """GHCR as the tagger reaches it: the token endpoint, the manifests by digest and by tag,
    and the ``PUT`` of a tag, which it holds from then on. Every request is kept.

    ``tags`` maps a tag to the bytes it points to, and ``indexes`` a digest to its index, by
    default the recorded one, in the repository ``path``. ``put_status`` is the status of a
    ``PUT``, and ``put_digest`` the ``Docker-Content-Digest`` of its ``201``: by default the
    digest of the body sent; ``NO_HEADER`` for none.
    """

    def __init__(
        self,
        tags: dict[str, bytes] | None = None,
        *,
        path: str = PATH,
        indexes: dict[str, bytes] | None = None,
    ) -> None:
        self.requests: list[httpx2.Request] = []
        self.tags = dict(tags or {})
        self.path = path
        self.indexes = {INDEX: INDEX_BYTES} if indexes is None else dict(indexes)
        self.token_status = 200
        self.token_text: str | None = None
        self.put_status = 201
        self.put_digest: str | None = None

    def transport(self) -> httpx2.MockTransport:
        return mock_transport(self)

    def methods(self) -> list[str]:
        return [f"{request.method} {request.url.path}" for request in self.requests]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        assert request.url.host == "ghcr.io", f"a request to {request.url.host}"
        path = request.url.path
        if path == "/token":
            if self.token_status != 200:
                body: dict[str, Any] = {"errors": [{"code": "DENIED"}]}
                if self.token_text is not None:
                    body["message"] = self.token_text
                return httpx2.Response(self.token_status, json=body)
            return httpx2.Response(200, json={"token": PUSH_SERVED})
        prefix = f"/v2/{self.path}/manifests/"
        assert path.startswith(prefix), f"asked {path}"
        reference = path.removeprefix(prefix)
        if request.method == "GET":
            body_bytes = self.indexes.get(reference, self.tags.get(reference))
            if body_bytes is None:
                return httpx2.Response(404, json={"errors": [{"code": "MANIFEST_UNKNOWN"}]})
            return httpx2.Response(200, content=body_bytes, headers={"Content-Type": OCI_INDEX})
        assert request.method == "PUT", f"a {request.method}"
        if self.put_status != 201:
            return httpx2.Response(self.put_status, json={"errors": [{"code": "UNAVAILABLE"}]})
        self.tags[reference] = request.content
        digest = self.put_digest or _sha(request.content)
        headers = {} if digest == NO_HEADER else {"Docker-Content-Digest": digest}
        return httpx2.Response(201, headers=headers)


def tagger(ghcr: Ghcr, audit: Recorder | None = None) -> GhcrTagger:
    return GhcrTagger(PATH, TAGGER_SENTINEL, audit=audit or Recorder(), transport=ghcr.transport())


def tag_events(audit: Recorder) -> list[dict[str, Any]]:
    return [event["details"] for event in audit.events if event["action"] == "ghcr.tag"]


def test_an_absent_tag_is_created_with_the_index_s_own_bytes_and_type() -> None:
    ghcr = Ghcr()

    assert tagger(ghcr).tag(INDEX, VERSION) == "created"

    assert ghcr.methods() == [
        "GET /token",
        f"GET /v2/{PATH}/manifests/{VERSION}",
        f"GET /v2/{PATH}/manifests/{INDEX}",
        f"PUT /v2/{PATH}/manifests/{VERSION}",
    ]
    put = ghcr.requests[-1]
    assert put.content == INDEX_BYTES
    assert put.headers["content-type"] == OCI_INDEX
    assert ghcr.tags[VERSION] == INDEX_BYTES


def test_a_tag_on_the_digest_is_present_and_nothing_is_written() -> None:
    ghcr = Ghcr({VERSION: INDEX_BYTES})

    assert tagger(ghcr).tag(INDEX, VERSION) == "present"

    assert not any(request.method == "PUT" for request in ghcr.requests)
    assert ghcr.methods()[-1] == f"GET /v2/{PATH}/manifests/{VERSION}"


def test_the_token_is_asked_once_with_basic_and_push_and_is_the_bearer_of_every_request_after() -> (
    None
):
    ghcr = Ghcr()
    writer = tagger(ghcr)

    writer.tag(INDEX, VERSION)
    writer.tag(INDEX, VERSION)  # present: the token is not asked again

    token, *after = ghcr.requests
    assert [request.url.path for request in ghcr.requests].count("/token") == 1
    assert dict(token.url.params) == {
        "scope": f"repository:{PATH}:pull,push",
        "service": "ghcr.io",
    }
    basic = base64.b64encode(f"gora:{TAGGER_SENTINEL}".encode()).decode()
    assert token.headers["authorization"] == f"Basic {basic}"
    for request in after:
        assert request.headers["authorization"] == f"Bearer {PUSH_SERVED}"
        assert TAGGER_SENTINEL not in str(request.headers) and basic not in str(request.headers)


def test_a_tag_on_another_digest_is_refused_and_not_moved() -> None:
    ghcr = Ghcr({VERSION: MOVED_BODY})

    with pytest.raises(RegistryTagMovedError) as info:
        tagger(ghcr).tag(INDEX, VERSION)

    assert not any(request.method == "PUT" for request in ghcr.requests)
    assert ghcr.tags[VERSION] == MOVED_BODY  # where it was
    message = str(info.value)
    assert VERSION in message and TAG_MOVED in message
    assert _sha(MOVED_BODY) not in message and INDEX not in message


PERSONS_TOKENS = {
    "classic": "ghp_-fake-registry-1",
    "fine-grained": "github_pat_-fake-registry-1",
    "empty": "",
    "not-a-b64token": "ghs_x y",
}


@pytest.mark.parametrize("token", PERSONS_TOKENS.values(), ids=list(PERSONS_TOKENS))
def test_a_person_s_token_is_refused_before_any_request(token: str) -> None:
    ghcr = Ghcr()
    audit = Recorder()

    with pytest.raises(ValueError) as info:
        GhcrTagger(PATH, token, audit=audit, transport=ghcr.transport()).tag(INDEX, VERSION)

    assert str(info.value) in (NOT_BEARER, NOT_INSTALLATION)  # the GitHub core's words
    assert ghcr.requests == [] and audit.events == []
    if token:
        assert token not in str(info.value)


@pytest.mark.parametrize("digest", [_sha(b"other"), NO_HEADER], ids=["another", "none"])
def test_a_put_answered_201_without_the_digest_is_an_error(digest: str) -> None:
    ghcr = Ghcr()
    ghcr.put_digest = digest

    with pytest.raises(RegistryError) as info:
        tagger(ghcr).tag(INDEX, VERSION)

    assert str(info.value) == (
        f"PUT /v2/{PATH}/manifests/{VERSION} failed: unexpected response "
        "(the answer is not 201 with a Docker-Content-Digest that is the digest)"
    )


def test_a_put_answered_503_is_one_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(egress, "_sleep", lambda seconds: None)
    ghcr = Ghcr()
    ghcr.put_status = 503

    with pytest.raises(RegistryError) as info:
        tagger(ghcr).tag(INDEX, VERSION)

    assert [request.method for request in ghcr.requests].count("PUT") == 1
    assert str(info.value).startswith(f"PUT /v2/{PATH}/manifests/{VERSION} -> 503")


def test_every_call_records_one_ghcr_tag_event_with_its_outcome() -> None:
    """The four outcomes, each of one call: created, present, refused with the digest GORA
    computed of the body it read, failed with the operation and the status."""
    audit = Recorder()
    common = {"repository": PATH, "tag": VERSION, "digest": INDEX}

    tagger(Ghcr(), audit).tag(INDEX, VERSION)
    tagger(Ghcr({VERSION: INDEX_BYTES}), audit).tag(INDEX, VERSION)
    moved = Ghcr({VERSION: MOVED_BODY})
    with pytest.raises(RegistryTagMovedError):
        tagger(moved, audit).tag(INDEX, VERSION)
    failing = Ghcr()
    failing.put_status = 503
    with pytest.raises(RegistryError):
        tagger(failing, audit).tag(INDEX, VERSION)
    refused_token = Ghcr()
    refused_token.token_status = 401
    with pytest.raises(RegistryError):
        tagger(refused_token, audit).tag(INDEX, VERSION)

    assert tag_events(audit) == [
        {**common, "outcome": "created"},
        {**common, "outcome": "present"},
        {**common, "outcome": "refused", "found": _sha(MOVED_BODY)},
        {
            **common,
            "outcome": "failed",
            "operation": f"PUT /v2/{PATH}/manifests/{VERSION}",
            "status": 503,
        },
        {**common, "outcome": "failed", "operation": "GET /token", "status": 401},
    ]
    assert audit.actions == ["ghcr.tag"] * 5


def test_a_token_endpoint_that_answers_404_is_a_failure_and_never_an_absent_tag() -> None:
    """Only the tag's own ``404`` is absent: a ``404`` of the token request writes nothing."""
    ghcr = Ghcr()
    ghcr.token_status = 404
    audit = Recorder()

    with pytest.raises(RegistryError):
        tagger(ghcr, audit).tag(INDEX, VERSION)

    assert ghcr.methods() == ["GET /token"]
    (event,) = tag_events(audit)
    assert (event["outcome"], event["operation"], event["status"]) == ("failed", "GET /token", 404)


def test_a_transport_failure_records_its_class_name_as_the_status() -> None:
    audit = Recorder()

    def answer(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    with pytest.raises(RegistryError):
        GhcrTagger(PATH, TAGGER_SENTINEL, audit=audit, transport=mock_transport(answer)).tag(
            INDEX, VERSION
        )

    (event,) = tag_events(audit)
    assert (event["operation"], event["status"]) == ("GET /token", "ConnectError")


def test_no_event_holds_a_token() -> None:
    audit = Recorder()
    tagger(Ghcr(), audit).tag(INDEX, VERSION)
    failing = Ghcr()
    failing.token_status = 401
    with pytest.raises(RegistryError):
        tagger(failing, audit).tag(INDEX, VERSION)

    text = json.dumps(audit.events)
    basic = base64.b64encode(f"gora:{TAGGER_SENTINEL}".encode()).decode()
    for secret in (TAGGER_SENTINEL, PUSH_SERVED, basic):
        assert secret not in text
    assert len(tag_events(audit)) == 2  # calibration: both were recorded


def test_a_token_endpoint_whose_text_reflects_the_token_shows_no_text() -> None:
    """The Basic credential egress hides is the base64 of ``gora:<token>``: the raw token is
    hidden by its shape. Calibration: a text that holds no token is shown, and neither carries
    the words of a read's refusal."""
    reflecting = Ghcr()
    reflecting.token_status = 401
    reflecting.token_text = f"bad credential {TAGGER_SENTINEL}"
    plain = Ghcr()
    plain.token_status = 401
    plain.token_text = "denied"

    with pytest.raises(RegistryError) as hidden:
        tagger(reflecting).tag(INDEX, VERSION)
    with pytest.raises(RegistryError) as shown:
        tagger(plain).tag(INDEX, VERSION)

    assert str(hidden.value) == "GET /token -> 401"
    assert str(shown.value) == "GET /token -> 401: denied"
    assert "public" not in str(hidden.value) + str(shown.value)


def test_the_registry_token_is_not_in_the_text_of_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GORA_REGISTRY_TOKEN", TAGGER_SENTINEL)
    settings = Settings()

    assert settings.registry_token.get_secret_value() == TAGGER_SENTINEL  # calibration
    for text in (repr(settings), str(settings), str(settings.model_dump())):
        assert TAGGER_SENTINEL not in text
    assert TAGGER_SENTINEL not in settings.model_dump_json()


@pytest.mark.parametrize(
    ("digest", "tag", "words"),
    [
        ("sha256:abc", VERSION, "digest"),
        (INDEX, "", "tag must be"),
        (INDEX, "-rc", "tag must be"),
        (INDEX, "a/b", "tag must be"),
        (INDEX, "x" * 129, "tag must be"),
    ],
)
def test_a_caller_s_mistake_is_a_value_error_before_any_request_and_no_event(
    digest: str, tag: str, words: str
) -> None:
    ghcr = Ghcr()
    audit = Recorder()

    with pytest.raises(ValueError, match=words):
        tagger(ghcr, audit).tag(digest, tag)

    assert ghcr.requests == [] and audit.events == []


def test_an_index_that_does_not_hash_to_its_digest_is_not_written() -> None:
    class Wrong(Ghcr):
        def __call__(self, request: httpx2.Request) -> httpx2.Response:
            if request.method == "GET" and request.url.path.endswith(INDEX):
                self.requests.append(request)
                return httpx2.Response(200, content=MOVED_BODY, headers={"Content-Type": OCI_INDEX})
            return super().__call__(request)

    ghcr = Wrong()

    with pytest.raises(RegistryError, match="not an OCI image index that hashes to it"):
        tagger(ghcr).tag(INDEX, VERSION)

    assert not any(request.method == "PUT" for request in ghcr.requests)


# --- the factory of the tagger -----------------------------------------------------------------


def settings_with(token: str, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("GORA_REGISTRY_TOKEN", token)
    return Settings()


def test_the_factory_checks_the_token_when_it_is_called(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError) as empty:
        registry_tagger(settings_with("", monkeypatch), audit=Recorder())
    with pytest.raises(ValueError) as person:
        registry_tagger(settings_with("ghp_-fake-registry-2", monkeypatch), audit=Recorder())

    assert str(empty.value) == NO_REGISTRY_TOKEN
    assert NO_REGISTRY_TOKEN == "GORA_REGISTRY_TOKEN is required to write a registry tag on ghcr.io"
    assert str(person.value) == NOT_INSTALLATION
    assert "ghp_" not in str(person.value)


def test_the_factory_gives_the_ghcr_tagger_of_an_image_and_refuses_another_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ghcr = Ghcr()
    audit = Recorder()
    factory = registry_tagger(
        settings_with(TAGGER_SENTINEL, monkeypatch), audit=audit, transport=ghcr.transport()
    )

    made = factory(IMAGE)

    assert isinstance(made, GhcrTagger)
    assert made.tag(INDEX, VERSION) == "created"
    assert tag_events(audit)[0]["repository"] == PATH  # the events go to the audit given
    with pytest.raises(ValueError, match=r"no adapter reads the registry quay\.io"):
        factory("quay.io/gora-tools/gora")
    with pytest.raises(ValueError, match="image must be"):
        factory("gora-tools/gora")


def test_the_registries_a_tag_is_written_to_are_the_registries_read() -> None:
    assert set(REGISTRY_TAGGERS) == set(REGISTRIES)
