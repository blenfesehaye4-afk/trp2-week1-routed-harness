# Sim Hours World & Scenario Admission Record

**Date**: 2026-12-09  
**Related Docs**: [interim/PLAYS.md](file:///C:/Users/Bibi/trp2-week1-routed-harness/interim/PLAYS.md), [interim/SOURCES.md](file:///C:/Users/Bibi/trp2-week1-routed-harness/interim/SOURCES.md), [PREDICTIONS.md](file:///C:/Users/Bibi/trp2-week1-routed-harness/PREDICTIONS.md)

This document records the admitted Copperline world and all three incident scenarios prepared from `interim/world/`. All three scenarios passed compile/check validation and sealed-half admission in Sim Hours.

---

## Admitted World

- **Sim Hours World**: `world/software/blenfesehaye4-copperline-routing`
- **Local `world.yaml` ID**: `software/copperline-routing`
- **Domain**: `software`
- **Version**: `1.0.0`
- **Title**: `Copperline`
- **Components (`10`)**:
  - `harbor-cli` (`builtin/ui_app@1`)
  - `router-plugin` (`software/relational-db@1.0.0`, `props: {}`)
  - `policy-db` (`builtin/postgres@1`)
  - `task-outbox` (`builtin/outbox@1`)
  - `pi-runtime` (`builtin/worker@1`)
  - `openrouter-gateway` (`builtin/external_api@1`)
  - `trace-events` (`builtin/message_log@1`)
  - `trace-sink` (`builtin/object_store@1`)
  - `trace-table` (`builtin/table@1`)
  - `cost-dashboard` (`builtin/dashboard@1`)

---

## Admitted Scenarios

All three scenario packs (`world.yaml`, `scenario.yaml`, `sealed.yaml`, `rubric.yaml`) passed compile/check and sealed-half admission in Sim Hours:

| # | Folder | Scenario ID / Slug | Version | Title | Root Cause (`component_id` / `mechanism`) | Oracle Action(s) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `interim/world/01-turn0-bailout` | `copperline-turn0-bailout` | `1.0.0` | Silent Turn-0 bailouts on cheap-routed sessions | `pi-runtime` / `poison-message` | `pi-rollback`, `outbox-redrive` |
| 2 | `interim/world/02-cache-cost-mispricing` | `copperline-cache-cost-mispricing` | `1.0.0` | Post-compaction cache-cost mispricing on the routing dashboard | `cost-dashboard` / `wrong-join-in-tile` | `dash-revert` |
| 3 | `interim/world/03-gateway-402-stepup` | `copperline-gateway-402-stepup` | `1.0.0` | OpenRouter gateway rejects mid-run model step-ups under scaled workers | `pi-runtime` / `rate-limit-per-process` | `pi-shared-limiter` |

### Local Pack Files & Archives

- `interim/world/01-turn0-bailout/` (`copperline-turn0-bailout`): `seed_policy.fixed = 3101`, `clock_origin = 2026-11-03T11:00:00Z`
- `interim/world/02-cache-cost-mispricing/` (`copperline-cache-cost-mispricing`): `seed_policy.fixed = 3202`, `clock_origin = 2026-11-04T09:00:00Z`
- `interim/world/03-gateway-402-stepup/` (`copperline-gateway-402-stepup`): `seed_policy.fixed = 3303`, `clock_origin = 2026-11-05T09:00:00Z`
