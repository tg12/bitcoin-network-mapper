# Security Policy

This repository is released for research and reuse, not as a hardened
production system.

## Scope

The following areas deserve extra caution:

- live trading paths
- Docker socket access through the autoheal sidecar
- handling of Coinbase API credentials
- any deployment that exposes RPC or management surfaces beyond a trusted LAN

## Reporting

If you find a security issue, do not open a public issue with exploit details.
Use GitHub private security reporting if enabled for the repository, or contact
the maintainer directly through GitHub.

## Operational guidance

- leave `PAPER_TRADE=true` unless you have reviewed the execution path
- never commit `.env`
- rotate any credentials that were ever used outside controlled local testing
- review Docker bind mounts before deploying on an internet-exposed host
