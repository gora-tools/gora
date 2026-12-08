---
status: accepted
date: 2026-12-07
decision-makers: the maintainer
---

# A port is declared in a module of the core, not in the service that uses it

## Context and Problem Statement

ADR-006 says a service reaches an external system only through a port, "a protocol declared in
`services/` by the service that consumes it, with the errors it may raise", and lists the ports.
ADR-002 (Contract) and ADR-008 (Layers) make the ports part of the core: `domain` and `services`
depend only on ports, adapters implement them and are wired in `transport/` and `api/`.

Read word for word, "by the service that consumes it" puts a port inside a service's module. Three
ports already live apart from any service: `CodeHost` in `services/code_host.py`, `Registry` and
`RegistryTagger` in `services/registry.py`. Four live inside the service that uses them, so
`adapters/code_hosts.py` imports `gora.services.reconcile` and `gora.services.registration`, whole
services, to reach `PromotionHost` and `TagWriter`. The port for a Git clone that release-model
section 13 row 36 plans has four consumers, so no one service can declare it; ADR-006's list of
ports does not name it.

## Considered Options

* Ports are declared in port modules of `services/`, which hold no service.
* Each port stays in the module of the service that consumes it.
* A top-level package `gora/ports/`.

## Decision Outcome

Chosen option: "port modules of `services/`", because it keeps what ADR-006 means, that a port
belongs to the core and not to an adapter, and works for a port with more than one consumer. A port
inside a service makes an adapter import the whole service; a port with several consumers has no
one service to live in. A package `gora/ports/` would add a layer ADR-008 does not have, change its
contracts and move `code_host.py` and `registry.py`, and hold nothing the services layer does not.

* **A port module** holds one port, or ports one adapter serves together (as `registry.py` does),
  with every type their signatures name that is not a domain type and the errors their adapters
  raise that a service catches. It holds no service, and imports the standard library, pydantic
  and `domain/`, and no module of a service.
* **An adapter imports the port module** it implements, never a service.
* **No list of ports is kept here**: a list in a record goes stale with each new port. Each port is
  named in release-model section 13 by the row that builds it. This record replaces ADR-006's
  list (the last sentence of its section Ports) and its words "by the service that consumes it".

### Consequences

* Good, because an adapter depends on a port module, not on a service and what it imports.
* Good, because a port with several consumers has one home.
* Bad, because that a port module imports no module of a service is held by review alone until a
  check reads it.

### Confirmation

Release-model section 13 row 36 builds it: the four ports leave their services for port modules,
and `adapters/code_hosts.py` stops importing a service. That services import no adapter is held by
import-linter (ADR-008). That a port module imports no module of a service has no check yet; the
backlog holds one.
