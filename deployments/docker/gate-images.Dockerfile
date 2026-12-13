# Gate-defining file (ADR-0016 rule 7). The container images the gates run, pinned by the
# digest of their multi-platform index. Never built: scripts/gate/image.sh prints one by its
# stage name, and the Makefile and CI take it from there. The file exists in this form so
# that Dependabot (docker), which reads every *Dockerfile, proposes their updates.
#
# linux-gate: make verify-linux and docker-platform-check. Its uv is the exact uv of the
#   Dockerfile's uv stage (tests/unit/test_build_pins.py): a uv bump changes both together.
# buildkit:   the builder of the release image, in CI and in the release workflow.
# registry:   the registry CI assembles the image index in, on every pull request that changes
#   code.
# scanner:    GORA's scanner image (scanner.Dockerfile), which scans the release image of each
#   platform in every pull request that changes code and in the release (make image-scan). Only a person moves
#   it, by the digest .github/workflows/scanner.yml prints: Dependabot ignores it.
# buildx:     the Docker CLI plugin that CI's builds run through, copied out of this image by
#   scripts/gate/install-tool.sh (nothing is downloaded from a release page).
# crane:      the tool that moves the per-platform images between CI jobs as OCI layouts, copied
#   out of this image the same way.

FROM ghcr.io/astral-sh/uv:0.13.14-python3.12-trixie@sha256:f42716e9cc0b6f323deb669566317eb469baac62688966b91a37a24441036218 AS linux-gate

FROM moby/buildkit:v0.35.1@sha256:baf6138eb8c37644800c7c913fba051e840ebb9ba13eaf92d92ef9a1712d0b4c AS buildkit

FROM registry:3.1.3@sha256:29172d09b5bc18e830ee72cb587f969766f6305b479daacab52575e1bbc27469 AS registry

FROM ghcr.io/gora-tools/gora-scanner@sha256:28c40a41d0c2418bcf40b28b4d2a2287a6fbc4550a2e932603f106180196a4e0 AS scanner

FROM docker/buildx-bin:0.39.1@sha256:65035f720fc63f266620394a62edcde2318b3611ceb50b77af984578d011a0d6 AS buildx

FROM gcr.io/go-containerregistry/crane:v0.22.1@sha256:1f968817b95790bed063f71175aa6b8ff879fa17064020415f3e18bb6e6a36e1 AS crane
