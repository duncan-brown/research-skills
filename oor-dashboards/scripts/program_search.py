#!/usr/bin/env python3
"""
Find proposals belonging to a sponsor program, across several match signals.

Sponsor Program is free text. In the current export it holds roughly 3,600
distinct values mixing solicitation numbers with program names, and it sometimes
names the wrong program outright. Matching on it alone undercounts badly:

    NSF CAREER, 20261210 export
      program field only    122 proposals,  3 funded
      title prefix only     146 proposals, 30 funded
      union                 197 proposals, 30 funded

Three funded versus thirty is the difference between a useful answer and a wrong
one, so every family below matches on program text, solicitation number, and
title convention together, gated on sponsor so another agency's similarly named
program cannot match.

    from scripts.load_investigator_activity import load, proposals
    from scripts.program_search import search, add_flags, FAMILIES

    p = proposals(load())
    hits = search(p, 'CAREER')          # family alias, solicitation, or free text
    print(hits[['fiscal_year','pi_name','title','match_basis']].head())

    flagged = add_flags(p)              # fam_<name> boolean per family
"""

import re

import pandas as pd

# ---------------------------------------------------------------- families ---
# program:      substrings sought in program_proposal + program_award
# solicitation: numbers sought in the same fields, spacing-insensitive
# title_prefix: title convention, matched at the start of the title
# title_keyword:substring sought anywhere in the title
# sponsor:      required substring in sponsor / prime_sponsor / federal_dept
# exclude:      regex of near misses dropped from the program-text signal

FAMILIES = {
    'NSF CAREER': {
        'program': ['CAREER', 'Faculty Early Career Development'],
        'solicitation': ['NSF 22-586', 'NSF 17-537', 'NSF 20-525', 'NSF 23-539'],
        'title_prefix': 'CAREER:',
        'sponsor': 'National Science Foundation',
        'exclude': r'Mid-?Career|Career.?Life|Career Transition|Advanced Career',
    },
    'NSF REU': {
        'program': ['REU', 'Research Experience for Undergraduate',
                    'Research Experiences for Undergraduate'],
        'solicitation': ['NSF 23-601', 'NSF 19-582', 'NSF 13-542'],
        'title_prefix': 'REU Site:',
        'sponsor': 'National Science Foundation',
        'exclude': r'REU Supplement',
    },
    'NSF MRI': {
        'program': ['MRI', 'Major Research Instrumentation'],
        'solicitation': ['NSF 23-519', 'NSF 18-513'],
        'title_prefix': 'MRI:',
        'sponsor': 'National Science Foundation',
    },
    'NSF Engines': {
        # Bare 'Engines' is not usable: it matches Engineering, Reaction
        # Engineering, Energy Storage Engine, and the Trailblazer Engineering
        # award. Require the full program name or its solicitation.
        # 'Regional Innovation Engine' deliberately does not match Regional
        # Innovation Strategies, Hubs, or Grants, which are other programs.
        'program': ['Regional Innovation Engine', 'NSF Engines'],
        'solicitation': ['NSF 23-593', 'NSF 22-690'],
        # One funded Engines proposal carries a program value naming NSF's
        # Smart and Connected Health program, so the title signal is required.
        'title_keyword': 'NSF Engines',
        'sponsor': 'National Science Foundation',
    },
    'NSF I-Corps': {
        'program': ['I-Corps', 'ICorps', 'Innovation Corps'],
        'sponsor': 'National Science Foundation',
    },
    'NIH R01': {
        'program': ['R01'],
        'solicitation': ['PA-20-185', 'PA-18-484'],
        'title_keyword': None,
        'sponsor': 'Health And Human Services',
    },
    'NIH R21': {
        'program': ['R21'],
        'sponsor': 'Health And Human Services',
    },
    'NIH center grant (P/U series)': {
        'program': ['P01', 'P20', 'P30', 'P50', 'U01', 'U19', 'U54'],
        'sponsor': 'Health And Human Services',
    },
    'DOE Early Career': {
        'program': ['Early Career Research Program', 'Early Career Award'],
        'sponsor': 'Energy',
    },
    # New York State AGENCIES, matched on sponsor rather than program text.
    # A bare 'New York' sponsor match pulls in NYU, CUNY, SUNY campuses, the
    # SUNY Research Foundation, and private funders such as the Central New York
    # Community Foundation and the New York State Health Foundation, none of
    # which are state agencies. Those are excluded explicitly.
    'New York State': {
        'sponsor_any': [
            'New York State Energy Research', 'NYSERDA',
            'New York State Education Department',
            'Council on the Arts', 'NYSCA',
            'Empire State Development', 'NYSTAR',
            'New York State Department', 'New York State Office',
            'New York State Division', 'NYS Department', 'NYS Office',
        ],
        'sponsor_exclude': (r'University|College|CUNY|SUNY|Research Foundation'
                            r'|Foundation|Hospital'),
    },
}

# Supplements attach to an existing award rather than being a new competitive
# submission, so they are flagged and kept out of family counts.
SUPPLEMENT_RE = r'\bsupplement\b|\bINTERN\b|\bROA\b|\bRET Supplement\b'

# GRFP is deliberately absent from FAMILIES. Those applications are submitted by
# students directly and no longer route through OSP, so a count would mislead.

_PROG_COLS = ['program_proposal', 'program_award']


def _program_text(p):
    parts = []
    for col in _PROG_COLS:
        if col in p.columns:
            parts.append(p[col].fillna('').astype(str))
        else:
            parts.append(pd.Series('', index=p.index))
    return parts[0].str.cat(parts[1:], sep=' || ')


def _sponsor_gate(p, sponsor):
    gate = pd.Series(False, index=p.index)
    for col in ('sponsor', 'prime_sponsor', 'federal_dept'):
        if col in p.columns:
            gate |= p[col].fillna('').astype(str).str.contains(
                re.escape(sponsor), case=False, na=False)
    return gate


def _solicitation_regex(sol):
    """'NSF 22-586' also matches 'NSF22-586', 'NSF-22-586', 'nsf 22 586'."""
    parts = [x for x in re.split(r'[\s\-]+', sol.strip()) if x]
    return r'[\s\-]*'.join(re.escape(x) for x in parts)


def match_family(p, spec):
    """Boolean mask plus a per-row description of which signals matched."""
    prog = _program_text(p)
    title = p['title'].fillna('').astype(str) if 'title' in p.columns \
        else pd.Series('', index=p.index)

    signals = {}

    terms = spec.get('program') or []
    if terms:
        mask = pd.Series(False, index=p.index)
        for term in terms:
            mask |= prog.str.contains(re.escape(term), case=False, na=False)
        if spec.get('exclude'):
            mask &= ~prog.str.contains(spec['exclude'], case=False, na=False,
                                       regex=True)
        signals['program field'] = mask

    sols = spec.get('solicitation') or []
    if sols:
        mask = pd.Series(False, index=p.index)
        for sol in sols:
            mask |= prog.str.contains(_solicitation_regex(sol), case=False,
                                      na=False, regex=True)
        signals['solicitation'] = mask

    if spec.get('title_prefix'):
        signals['title prefix'] = title.str.strip().str.upper().str.startswith(
            spec['title_prefix'].strip().upper())

    if spec.get('title_keyword'):
        signals['title keyword'] = title.str.contains(
            re.escape(spec['title_keyword']), case=False, na=False)

    sponsor_any = spec.get('sponsor_any') or []
    if sponsor_any:
        mask = pd.Series(False, index=p.index)
        for term in sponsor_any:
            mask |= _sponsor_gate(p, term)
        signals['sponsor'] = mask

    if not signals:
        raise ValueError('Family spec has no match signals: %r' % spec)

    matched = pd.concat(signals.values(), axis=1).any(axis=1)

    if spec.get('sponsor'):
        matched &= _sponsor_gate(p, spec['sponsor'])

    if spec.get('sponsor_exclude'):
        bad = pd.Series(False, index=p.index)
        for col in ('sponsor', 'prime_sponsor'):
            if col in p.columns:
                bad |= p[col].fillna('').astype(str).str.contains(
                    spec['sponsor_exclude'], case=False, na=False, regex=True)
        matched &= ~bad

    matched &= ~is_supplement(p)

    basis = pd.Series('', index=p.index)
    for name, mask in signals.items():
        basis = basis.where(~mask, basis.str.cat(pd.Series(name, index=p.index),
                                                 sep=', ').str.lstrip(', '))
    return matched, basis


def is_supplement(p):
    prog = _program_text(p)
    title = p['title'].fillna('').astype(str) if 'title' in p.columns \
        else pd.Series('', index=p.index)
    return (prog.str.contains(SUPPLEMENT_RE, case=False, na=False, regex=True)
            | title.str.contains(SUPPLEMENT_RE, case=False, na=False, regex=True))


def add_flags(p):
    """Add fam_<family> booleans, is_supplement, and match_basis_<family>."""
    out = p.copy()
    out['is_supplement'] = is_supplement(out)
    for name, spec in FAMILIES.items():
        mask, basis = match_family(out, spec)
        out['fam_' + name] = mask
        out['basis_' + name] = basis.where(mask, '')
    return out


def search(p, query):
    """
    Find proposals by family alias, solicitation number, or free text.

    Returns matching proposals with a match_basis column naming the signals that
    fired. Always read match_basis before quoting a count: a result resting on
    one weak signal deserves to be reported as such.
    """
    for name, spec in FAMILIES.items():
        aliases = {name.lower()}
        aliases.update(t.lower() for t in spec.get('program') or [])
        aliases.update(t.lower() for t in spec.get('sponsor_any') or [])
        if query.strip().lower() in aliases:
            mask, basis = match_family(p, spec)
            out = p[mask].copy()
            out['match_basis'] = basis[mask]
            out.attrs['family'] = name
            return out.sort_values('fiscal_year', ascending=False)

    # Solicitation number, e.g. 'NSF 22-586' or 'PA-20-185'
    if re.match(r'^[A-Za-z]{2,4}[\s\-]?\d', query.strip()):
        prog = _program_text(p)
        mask = prog.str.contains(_solicitation_regex(query), case=False,
                                 na=False, regex=True)
        if mask.any():
            out = p[mask].copy()
            out['match_basis'] = 'solicitation'
            return out.sort_values('fiscal_year', ascending=False)

    # Free text across program fields and title
    prog = _program_text(p)
    title = p['title'].fillna('').astype(str) if 'title' in p.columns \
        else pd.Series('', index=p.index)
    in_prog = prog.str.contains(re.escape(query), case=False, na=False)
    in_title = title.str.contains(re.escape(query), case=False, na=False)
    mask = in_prog | in_title
    out = p[mask].copy()
    out['match_basis'] = (in_prog[mask].map({True: 'program field', False: ''})
                          .str.cat(in_title[mask].map({True: 'title', False: ''}),
                                   sep=', ').str.strip(', '))
    return out.sort_values('fiscal_year', ascending=False)


def baseline_table(p):
    """Proposal count and success rate per family, for documentation."""
    rows = []
    for name, spec in FAMILIES.items():
        mask, _ = match_family(p, spec)
        sub = p[mask]
        resolved = sub[sub['outcome'].isin(['funded', 'declined'])]
        rate = (100.0 * (resolved['outcome'] == 'funded').mean()
                if len(resolved) else None)
        rows.append({'family': name, 'proposals': len(sub),
                     'funded': int((sub['outcome'] == 'funded').sum()),
                     'resolved': len(resolved),
                     'success_pct': None if rate is None else round(rate, 1)})
    return pd.DataFrame(rows).sort_values('proposals', ascending=False)
