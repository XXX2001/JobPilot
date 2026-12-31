# Architecture

**Audience:** anyone who followed an older link to this page.

The architecture is described on one page for each module. Start at the [system overview](architecture/README.md): what runs, how the modules call each other, and the path of a job from discovery to a sent application.

This file held an overview of an earlier design: two tiers of scraping, two tiers of form filling and a morning batch. The code has changed since. That text is kept as [history](archive/architecture-2026-06.md); do not use it to understand or change the code.

## Where each old section went

| You look for | Page |
| --- | --- |
| Overview, diagram, modules | [system overview](architecture/README.md) |
| How a form is filled and sent | [form driver](architecture/form-driver.md), [prepare queue and autopilot](architecture/prepare-queue-and-autopilot.md), [apply engine](architecture/apply-engine.md) |
| How jobs are found and sorted | [job discovery](architecture/job-discovery.md), [matching and shortlist](architecture/matching-and-shortlist.md) |
| Database tables | [data model](architecture/data-model.md), [table list](reference/generated/db-tables.md) |
| Why the code is as it is | the decision records in the [documentation portal](README.md), and [what the owner wants](direction.md) |

## Deployment

See [deployment](deployment.md) and [runtime](architecture/runtime.md).

## Credentials & encryption

See [secrets](architecture/security.md#secrets) and [the encryption key](architecture/security.md#the-encryption-key).
