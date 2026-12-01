"""Evidence domain: the rules GORA holds a build's evidence to (ADR-018 sections 2 and 3,
ADR-027 section 7).

Pure: callers pass bytes and values, nothing here reads a registry, a certificate or the
network. Verifying a signature and reading a certificate's fields are the adapters'.

- ``certificate``: the fields of a CI signer's certificate, and their binding to the
  repository, the ref and the commit its role requires (ADR-027 section 7).
- ``provenance``: SLSA provenance in the one form GORA accepts, GitHub's ``workflow/v1``, its
  binding to the artifact's declaration and to the builder's certificate, and the build level
  it gives (ADR-018 sections 2 and 3).
- ``index``: an OCI image index, read for its platform manifests, the attestation manifests
  buildx adds left out, and the source commit it carries (ADR-018 section 2, L9).
- ``attestations``: what GORA reads of a verified signature statement and of an SBOM statement,
  and the kind of a statement (ADR-018 section 2, ADR-027 section 6), and GORA's own
  verification summary of the evidence check, read back (ADR-027 sections 2 and 7).
- ``summary``: the predicate of GORA's verification summary of the evidence check, and its
  building (ADR-018 section 4, ADR-026 section 15, ADR-027 sections 1 and 2).

``gora.services.evidence`` joins them, and ``gora register``, with or without ``--dry-run``,
and ``gora summary`` call it.
"""
