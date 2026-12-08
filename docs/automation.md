# Automation

## Phases and labels

Issues are grouped into six milestones, one per build phase, worked through in order:

| Milestone | Covers |
|---|---|
| Phase 1: Foundation | Repo skeleton, data samples, planted faults. |
| Phase 2: Server tools | Fact tools and retail checks. |
| Phase 3: Cleaning | Cleaning plan, fixes, validation. |
| Phase 4: Skill and evaluation | First skill, scoring, first full run on the real data. |
| Phase 5: Advanced AI | Mapping memory, three agents with the critic loop. |
| Phase 6: Proof and polish | Reuse run on the second dataset, README and results. |

Every issue carries one label from each of the first three groups. The fourth group tracks the automation.

- **Area**: the part of the project the issue touches. `area:repo`, `area:data`, `area:server`, `area:cleaning`, `area:skill`, `area:eval`, `area:docs`, `area:automation`.
- **Type**: the kind of change. `type:feature`, `type:fix`, `type:docs`.
- **Size**: how much work it is. `size:S`, `size:M`, `size:L`. `size:L` means the issue is too big for one pull request: split it before it starts.
- **Status**: `codex-ready` starts Codex on the issue. `needs-human` means the review loop stopped and a person decides what happens next.

Only `codex-ready` starts the automation. Milestones and the other labels are for planning and filtering and never trigger a run. Add `codex-ready` to one issue at a time, after the previous pull request is merged.
