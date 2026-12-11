#!/usr/bin/env python3
"""
Load any Investigator Activity export and normalize it to one canonical schema.

Three different exports live in /mnt/project and their columns do not agree:

  20250413_Investigator_Activity.xlsx            legacy InfoEd, FROZEN 2025-04-13
  20260826_Investigator_Activity_Peoplesoft.xlsx PeopleSoft interim, partial (~3.4k rows)
  20261210_Investigator_Activity.xlsx            current PeopleSoft, FY2014 to date

They differ in column names, in the Status vocabulary, and in how roles are
spelled. Code written against one breaks on the others, so load through this
module and work with the canonical column names below.

    from scripts.load_investigator_activity import (
        load, proposals, outcome, latest_file)

    df = load()                 # newest current-schema export
    p  = proposals(df)          # one row per proposal

Canonical columns produced regardless of source schema:

    proposal_id, fiscal_year, pi_name, pi_unit, pi_dept, title,
    program_proposal, program_award, sponsor, prime_sponsor, federal_dept,
    status, outcome, start_date, end_date,
    investigator_name, investigator_role, role_norm,
    amount_requested, amount_anticipated, amount_awarded

The original columns are preserved alongside these, so existing code that reads
a source column still works.
"""

import glob
import os
import re

import numpy as np
import pandas as pd

PROJECT_DIR = '/mnt/project'

# ---------------------------------------------------------------- schemas ---

CURRENT = 'current'            # 20261210 and later
INTERIM = 'peoplesoft_interim'  # 20260826
LEGACY = 'legacy'              # 20250413, frozen

_SCHEMA_MARKERS = {
    CURRENT: 'Proposal Sponsor Program',
    INTERIM: 'Sponsor Program (Proposal)',
    LEGACY: 'Sponsor Program',
}

# source column -> canonical name, per schema
_MAP = {
    CURRENT: {
        'Proposal ID': 'proposal_id', 'Fiscal Year': 'fiscal_year',
        'PI Name': 'pi_name', 'PI Unit': 'pi_unit', 'PI Dept': 'pi_dept',
        'Proposal Title': 'title',
        'Proposal Sponsor Program': 'program_proposal',
        'Award Sponsor Program': 'program_award',
        'Sponsor Name': 'sponsor', 'Prime Sponsor': 'prime_sponsor',
        'Federal Department': 'federal_dept', 'Proposal Status': 'status',
        'Start Date': 'start_date', 'End Date': 'end_date',
        'Investigator Name': 'investigator_name',
        'Investigator Role': 'investigator_role',
        'Total Proposal Amount': 'amount_requested',
        'Total Anticipated Amount': 'amount_anticipated',
        'Total Awarded To Date': 'amount_awarded',
    },
    INTERIM: {
        'Proposal ID': 'proposal_id', 'Fiscal Year': 'fiscal_year',
        'PI Name': 'pi_name', 'PI Unit': 'pi_unit', 'PI Dept': 'pi_dept',
        'Proposal Title': 'title',
        'Sponsor Program (Proposal)': 'program_proposal',
        'Sponsor Program (Award)': 'program_award',
        'Sponsor Name': 'sponsor', 'Prime Sponsor': 'prime_sponsor',
        'Federal Department': 'federal_dept', 'Proposal Status': 'status',
        'Start Date': 'start_date', 'End Date': 'end_date',
        'Investigator Name': 'investigator_name',
        'Investigator Role': 'investigator_role',
        'Total Proposal Amount': 'amount_requested',
        'Total Anticipated Amount': 'amount_anticipated',
        'Total Awarded To Date': 'amount_awarded',
    },
    LEGACY: {
        'Inst No': 'proposal_id', 'Proposal Fiscal Yer': 'fiscal_year',
        'PI Name': 'pi_name', 'Unit Name': 'pi_unit', 'Department': 'pi_dept',
        'Project Title': 'title', 'Sponsor Program': 'program_proposal',
        'Spon Name': 'sponsor', 'Orig Sponsor Name': 'prime_sponsor',
        'Status': 'status', 'Proj Start Date': 'start_date',
        'Proj End Date': 'end_date',
        'Investigator Name': 'investigator_name', 'Role': 'investigator_role',
        'Total Requested': 'amount_requested',
        'Total Anticipated': 'amount_anticipated',
        'Total Awarded': 'amount_awarded',
    },
}

# Investigator-level columns: real values on every row, never forward-filled.
_INVESTIGATOR_COLS = {
    CURRENT: ['Role Display', 'Investigator Name', 'Investigator Role',
              'Business Title'],
    INTERIM: ['Role Display', 'Investigator Name', 'Investigator Role',
              'Business Title'],
    LEGACY: ['Investigator Name', 'Role'],
}

# ---------------------------------------------------------------- outcome ---

# Current and interim exports use plain-language dispositions.
_FUNDED = {'Awarded', 'Programmatically Closed', 'Destroyed', 'Fully Closed',
           'Expired', 'Expired - Pending Closure of All Associated Projects',
           'Accepted Award',
           # legacy InfoEd workflow states
           'Funded - Active'}
_DECLINED = {'Disapproved', 'Rejected', 'Declined by Sponsor'}
_PENDING = {'Submitted', 'Draft', 'Pending'}
_WITHDRAWN = {'Withdrawn'}


def outcome(status):
    """Map a Proposal Status to funded / declined / pending / withdrawn / other."""
    if status in _FUNDED:
        return 'funded'
    if status in _DECLINED:
        return 'declined'
    if status in _PENDING:
        return 'pending'
    if status in _WITHDRAWN:
        return 'withdrawn'
    return 'other'


_ROLE_NORM = {
    'PI': 'lead_pi', 'PD/PI': 'lead_pi', 'PI/PD': 'lead_pi',
    'COPI': 'co_pi', 'CO-PI': 'co_pi', 'CO PI': 'co_pi', 'CO-I': 'co_pi',
    'COI': 'co_pi', 'CO-INVESTIGATOR': 'co_pi',
    'SRKEY': 'senior_key', 'SRKY': 'senior_key',
    'SENIOR KEY': 'senior_key', 'SENIOR/KEY': 'senior_key',
}


def normalize_role(role):
    """Collapse role spellings to lead_pi / co_pi / senior_key / other."""
    if not isinstance(role, str):
        return 'unknown'
    key = role.strip().upper()
    if key in _ROLE_NORM:
        return _ROLE_NORM[key]
    if 'SUBPROJECT' in key:
        return 'subproject_pi'
    if key.startswith('PI') or key in ('PD',):
        return 'lead_pi'
    if 'CO' in key and ('PI' in key or 'I' == key.replace('CO', '').strip('-_ ')):
        return 'co_pi'
    if 'SR' in key or 'SENIOR' in key or 'KEY' in key:
        return 'senior_key'
    return 'other'


# ------------------------------------------------------------------ files ---

def detect_schema(columns):
    cols = set(str(c) for c in columns)
    for schema in (CURRENT, INTERIM, LEGACY):
        if _SCHEMA_MARKERS[schema] in cols:
            return schema
    raise ValueError('Unrecognized Investigator Activity schema. Columns: %s'
                     % sorted(cols))


def latest_file(project_dir=PROJECT_DIR, include_interim=False):
    """
    Newest Investigator Activity export by date prefix.

    The frozen legacy export (20250413) sorts oldest and is never chosen while a
    newer file exists. The PeopleSoft interim export is skipped unless asked for:
    it is a partial extract of roughly 3,400 rows.
    """
    paths = glob.glob(os.path.join(project_dir, '*Investigator_Activity*.xlsx'))
    if not include_interim:
        paths = [p for p in paths if 'peoplesoft' not in os.path.basename(p).lower()]
    if not paths:
        raise FileNotFoundError('No Investigator Activity export in %s' % project_dir)

    def datekey(path):
        digits = re.sub(r'\D', '', os.path.basename(path))
        return digits[:8].ljust(8, '0')
    return sorted(paths, key=datekey)[-1]


def load(path=None, project_dir=PROJECT_DIR):
    """
    Load an export and add canonical columns. Pass a path to force a file;
    otherwise the newest non-interim export is used.
    """
    path = path or latest_file(project_dir)
    df = pd.read_excel(path, sheet_name=0)
    df = df.loc[:, ~df.columns.astype(str).str.startswith('Unnamed')]

    # Blanks are written as a single space in these exports.
    for col in df.columns:
        if df[col].dtype == object or pd.api.types.is_string_dtype(df[col]):
            df[col] = df[col].apply(
                lambda v: np.nan if isinstance(v, str) and v.strip() == '' else v)

    schema = detect_schema(df.columns)

    # Proposal-level fields appear only on the first row of each proposal.
    # Scope the fill so investigator names never bleed across proposals.
    proposal_cols = [c for c in df.columns if c not in _INVESTIGATOR_COLS[schema]]
    df[proposal_cols] = df[proposal_cols].ffill()

    for src, canon in _MAP[schema].items():
        if src in df.columns:
            df[canon] = df[src]

    if 'proposal_id' not in df.columns:
        raise ValueError('No proposal identifier found for schema %s' % schema)

    df['outcome'] = df['status'].map(outcome)
    df['role_norm'] = df['investigator_role'].map(normalize_role)

    for col in ('amount_requested', 'amount_anticipated', 'amount_awarded'):
        if col in df.columns:
            df[col] = _money(df[col])

    df.attrs['schema'] = schema
    df.attrs['source_file'] = os.path.basename(path)
    df.attrs['is_frozen'] = (schema == LEGACY)
    return df


def _money(series):
    """
    '$1,234.00' and '-' both appear; return float with NaN for missing.

    Test for a string dtype rather than `dtype == object`: pandas 3 reads these
    columns as the 'str' dtype, which is not object, and a plain to_numeric on
    '$600,000.00' silently yields NaN for every row.
    """
    if not (series.dtype == object or pd.api.types.is_string_dtype(series)):
        return pd.to_numeric(series, errors='coerce')
    cleaned = (series.astype(str)
               .str.replace(r'[\$,]', '', regex=True)
               .str.strip()
               .replace({'-': np.nan, 'nan': np.nan, '': np.nan}))
    return pd.to_numeric(cleaned, errors='coerce')


def proposals(df, include_subprojects=False):
    """
    One row per proposal, carrying the lead PI from the PI Name column.

    Dollar fields repeat on every investigator row, so always dedupe through
    this before summing money.

    In the legacy export the atomic record is Inst No, and 446 rows carry an
    Inst No like 'SP-26216-1'. Those are subproject records sharing a parent
    proposal: counting them inflates proposal counts and double counts dollars.
    They are excluded unless subprojects are the point of the analysis.
    """
    out = df.drop_duplicates('proposal_id').copy()
    if not include_subprojects:
        is_sub = out['proposal_id'].astype(str).str.startswith('SP-')
        out = out[~is_sub]
    return out


def investigators(df, proposal_ids=None):
    """Every named investigator, optionally limited to given proposals."""
    sub = df if proposal_ids is None else df[df['proposal_id'].isin(proposal_ids)]
    cols = ['proposal_id', 'investigator_name', 'investigator_role', 'role_norm']
    return sub[[c for c in cols if c in sub.columns]].dropna(
        subset=['investigator_name'])


def success_rate(p):
    """Funded over funded plus declined. Pending and withdrawn excluded."""
    resolved = p[p['outcome'].isin(['funded', 'declined'])]
    if resolved.empty:
        return None
    return 100.0 * (resolved['outcome'] == 'funded').mean()
