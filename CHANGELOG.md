# Change log

## 0.2.0 — 2027-01-01

- Separate grid settlement from standalone SQL; signed HTTPS requests, local
  MoneyD journal, protected escrow, treasury, refund and recovery operations.
- Guard direct wallet methods against conflicting flags; lock and validate
  balances, block duplicate settlement, retry interrupted notification delivery.
- Add resident consent, private history, usage, spending caps, tier benefits,
  allowance reservations, discounts and strict linked-subject checks.
- Add authenticated bulk manager settings, discovery schedule, group and
  provider actions, filtering, pricing, preview and previous-catalog restore.
- Scope native generation guards to grid identities, preserve other accounts.
- Test isolated MySQL and MariaDB, real MoneyD code with synthetic sessions,
  disposable WebUI authentication, failure paths and browser workflows.

## 0.1.0

- Initial standalone Pipe, SQL ledger and loopback model editor.
