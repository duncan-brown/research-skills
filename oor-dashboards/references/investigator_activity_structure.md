# Investigator Activity - Structure and Parsing

## Why this dataset exists

Proposal Details and Award Details carry one row per proposal or award and name
only the lead PI. Investigator Activity carries **one row per investigator per
proposal**, so Co-PIs and senior/key personnel are visible, and it is the only
export in this project that carries **Sponsor Program**. Those two things are
what it is for.

## Three exports, three schemas

All three sit in `/mnt/project` at once. Their columns do not agree, so code
written against one breaks on the others. Always load through
`scripts/load_investigator_activity.py`, which detects the schema and emits
canonical column names.

| File | Schema | Rows | Coverage | Use |
|---|---|---|---|---|
| `20261210_Investigator_Activity.xlsx` | `current` | 13,485 | FY2014-FY2027, live | **Default. Use this.** |
| `20260826_Investigator_Activity_Peoplesoft.xlsx` | `peoplesoft_interim` | 3,448 | FY2024-FY2027 only | Partial extract. Skip unless comparing exports. |
| `20250413_Investigator_Activity.xlsx` | `legacy` | 13,312 | FY2014-FY2025 (partial) | **Frozen at 2025-04-13.** Historical reference only. |

The current export was briefly named `2026_12_10_Investigator_Activity_Table.xlsx`
before being renamed to the standard convention. `latest_file()` matches
`*Investigator_Activity*.xlsx` so either name is found, skips the Peoplesoft
interim file, and sorts by date prefix, which never selects the frozen 2025
export while a newer one exists.

## Canonical columns

`load()` adds these regardless of source schema, keeping the original columns
alongside them:

```
proposal_id, fiscal_year, pi_name, pi_unit, pi_dept, title,
program_proposal, program_award, sponsor, prime_sponsor, federal_dept,
status, outcome, start_date, end_date,
investigator_name, investigator_role, role_norm,
amount_requested, amount_anticipated, amount_awarded
```

## Parsing requirements

**Scoped forward fill.** Proposal-level fields appear only on the first row of
each proposal. Investigator-level fields (`Role Display`, `Investigator Name`,
`Investigator Role`, `Business Title`) appear on every row. A global forward fill
copies investigator names down across proposal boundaries. The loader fills only
proposal-level columns.

**Blanks are a single space**, not an empty cell. Strip before testing for null.

**Dollars are strings** like `$600,000.00`, with `-` for missing. Under pandas 3
these columns read as the `str` dtype rather than `object`, so a dtype check
written as `dtype == object` silently skips the conversion and every amount
becomes NaN. The loader tests `pd.api.types.is_string_dtype` as well.

**Dedupe before summing.** Dollar fields repeat on every investigator row of a
proposal. `proposals()` dedupes; summing the raw frame multiplies each proposal
by its investigator count.

**Legacy subprojects.** In the legacy export 446 rows carry an `Inst No` like
`SP-26216-1`. These are subproject records sharing a parent proposal.
`proposals()` excludes them by default; pass `include_subprojects=True` only when
subprojects are the point. With them excluded the legacy export yields 7,590
proposals and a 40.3 percent overall success rate, which matches the figures this
project has historically documented.

## Status and outcome

The current and interim exports use plain-language dispositions. The legacy
export uses InfoEd workflow states. `outcome()` maps both.

| Status | Outcome |
|---|---|
| Awarded, Accepted Award, Funded - Active | funded |
| Programmatically Closed, Destroyed, Fully Closed, Expired, Expired - Pending Closure | funded |
| Disapproved, Rejected, Declined by Sponsor | declined |
| Submitted, Draft, Pending | pending |
| Withdrawn | withdrawn |

Success rate is funded over funded plus declined; pending and withdrawn are
excluded from the denominator. In the legacy export `Pending` means unresolved
as of 2025-04-13 and is stale, so do not compute a success rate for FY2025 from
it. The current export has no such problem.

## Roles

`normalize_role()` collapses role spellings into `lead_pi`, `co_pi`,
`senior_key`, `subproject_pi`, `other`, `unknown`. The legacy export has 124
distinct role strings; the current export has six (`PI`, `COPI`, `CO-PI`,
`CO-I`, `SRKEY`, `SRKY`). Treat `pi_name` as authoritative for the lead PI and
use `role_norm` for everyone else.

## Sponsor Program: never match on it alone

`program_proposal` holds roughly 3,600 distinct free-text values mixing
solicitation numbers with program names, and it is sometimes simply wrong.
Measured on NSF CAREER in the 20261210 export:

| Signal | Proposals matched | Funded found |
|---|---|---|
| Program field only | 122 | 3 |
| Title prefix only | 146 | 30 |
| Union of all signals | 245 | 38 |

Two funded CAREER awards carry a program value naming a different NSF program.
One funded NSF Engines award carries a program value naming Smart and Connected
Health. A program-field-only answer reports 3 CAREER awards where there are at
least 30.

`scripts/program_search.py` therefore matches on program text, solicitation
number (spacing-insensitive), and title convention together, gated on sponsor,
and returns a `match_basis` column naming which signals fired. Read it before
quoting a count.

## Family baselines, 20261210 export, FY2014-FY2027

Computed with `baseline_table()`. Success rate is on resolved proposals only.

| Family | Proposals | Funded | Resolved | Success % |
|---|---|---|---|---|
| NIH R01 | 434 | 49 | 359 | 13.6 |
| New York State | 335 | 202 | 303 | 66.7 |
| NSF CAREER | 245 | 38 | 231 | 16.5 |
| NIH R21 | 196 | 34 | 153 | 22.2 |
| NSF REU | 52 | 19 | 50 | 38.0 |
| DOE Early Career | 27 | 0 | 27 | 0.0 |
| NSF MRI | 26 | 6 | 26 | 23.1 |
| NIH center grant (P/U series) | 22 | 6 | 12 | 50.0 |
| NSF I-Corps | 5 | 1 | 1 | 100.0 |
| NSF Engines | 2 | 1 | 2 | 50.0 |

These supersede the FY2014-FY2025 baselines computed from the frozen export.
They are higher across the board because the current export adds roughly 20
months of activity and fills program values the frozen export left blank.

Notes on individual families:

- **New York State** matches state *agencies* on sponsor, not program text. A
  bare "New York" sponsor match pulls in NYU, CUNY, SUNY campuses, the SUNY
  Research Foundation, and private funders such as the Central New York
  Community Foundation; those are excluded explicitly.
- **NSF Engines** requires the full program name or the title, because bare
  "Engines" matches Engineering, Reaction Engineering, and the Trailblazer
  Engineering award.
- **Supplements** (REU Supplement, INTERN, ROA) are flagged by `is_supplement()`
  and excluded from family counts: they attach to an existing award rather than
  being a new competitive submission.
- **NSF GRFP is deliberately not a family.** Those applications are submitted by
  students directly and no longer route through OSP, so a count would mislead.
- **DOE Early Career at zero awards** is verified, not a matching failure.

## Joining to other datasets

Join on `proposal_id`. In the current export this is the `CON#####` form that
matches Proposal Details' Proposal ID. In the legacy export the atomic record is
`Inst No`, which matches the numeric-form Proposal IDs; `Con Number` is populated
only for later years, and its absence says nothing about the proposal. Never
infer outcome from whether a CON number is present.

For dollars, Proposal Details is authoritative for the proposed amount and Award
Details for the awarded amount. The amounts in Investigator Activity are usable
when status is resolved, which saves a second file load, but the other two files
win when the number matters.
