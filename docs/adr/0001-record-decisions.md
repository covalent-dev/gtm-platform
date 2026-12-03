# 1. Record technical decisions here

Status: accepted 2026-11-17 (COV-23)

## Context
The GTM proof is built ticket by ticket by agents and reviewed by one person. The reasons for a design have to
outlive the session that chose it.

## Decision
Technical decisions are one short markdown file each in `docs/adr/`, numbered, with Context, Decision and
Consequences, written in the PR that makes the change. Business decisions stay in the owner's decision log,
not in this repo.

## Consequences
A reviewer reads the decision next to the diff. A decision that changes gets a new ADR that supersedes the old
one; the old file stays.
