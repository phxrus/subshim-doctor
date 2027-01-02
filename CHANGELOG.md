# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2027-01-02

### Added
- Repository skeleton: README with v1 scope and non-goals, package stub,
  CI workflow for Linux and Windows, MIT license, and placeholder
  configuration schema.
- First read-only dry-run scan: fail-closed configuration loading and
  validation, platform-neutral library path validation, local audio header
  probing, Navidrome library fetch, Subshim `search3` candidate matching with
  exact ISRC and deterministic reported-hint ranking, read-only state
  freshness and recovery-intent reporting, and redacted human-readable report
  output. Apply/replacement is not implemented and remains gated on provider
  identifier coverage greater than zero. (#3)
