---
status: accepted
date: 2026-12-07
decision-makers: the maintainer
---

# Ports live in `services/ports/`, below the scenarios that use them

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
ports does not name it. And in `services/` a port module and a scenario (a module that sequences a
command, ADR-008's "sequencing") sit side by side, told apart only by their names, so no check can
hold that a port imports no scenario.

## Considered Options

* A subpackage `services/ports/`, below the scenarios.
* Port modules beside the scenarios in `services/`.
* Each port in the module of the service that consumes it.
* A top-level package `gora/ports/`.

## Decision Outcome

Chosen option: "a subpackage `services/ports/`", because it keeps what ADR-006 means, that a port
belongs to the core and not to an adapter, works for a port with more than one consumer, and tells
a port from a scenario by its place in the tree, which a check can read. Beside the scenarios, a
port is told from a scenario only by its name, and the rule that a port imports no scenario is held
by review alone. A port inside a service makes an adapter import the whole service, and a port with
several consumers has no one service to live in. A package `gora/ports/` would add a layer ADR-008
does not have and change its contracts, and hold nothing a subpackage of `services/` does not.

* **`services/`** holds the scenarios and one subpackage, `services/ports/`, which holds every
  port.
* **A port module** holds one port, or the ports onto one external system (as `registry.py` holds
  the image registry's reader and tagger), with every type their signatures name that is not a
  domain type and the errors their adapters raise that a service catches. It imports the standard
  library, pydantic and `domain/`, and no scenario.
* **An adapter imports of `services/` only `services/ports/`**, never a scenario.
* **No list of ports is kept here**: a list in a record goes stale with each new port. Each port is
  named in release-model section 13 by the row that builds it. This record replaces ADR-006's
  list (the last sentence of its section Ports) and its words "by the service that consumes it".

### Consequences

* Good, because an adapter depends on port modules, not on a scenario and what it imports.
* Good, because a port with several consumers has one home.
* Good, because the rules of this record on what a port and an adapter import of GORA are held by
  a check, not by review.
* Bad, because that a port module imports no library but the standard library and pydantic is held
  by review alone.
* Bad, because `code_host.py` and `registry.py` move, and every import of them is rewritten.

### Confirmation

Release-model section 13 row 36 builds it, and until it is built none of this is in force. Then
import-linter holds it, beside ADR-008's two contracts: a layers contract in `gora.services` puts
the scenarios above `ports` and is exhaustive, so every new module of `services/` is placed in one
of the two; a forbidden contract keeps `gora.services.ports` off every module of GORA but
`domain/`; and one keeps `gora.adapters` off every scenario.
