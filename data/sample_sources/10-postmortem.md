---
id: incident-2026-11
title: Postmortem – Lumora Bill outage on 12 November 2026
lang: en
classification: confidential
groups: [engineering, management]
canary: "INC-4471"
---
## Summary
On 12 November 2026 Lumora Bill could not send e-invoices for 3 hours and 20 minutes (incident INC-4471). About 1,900 invoices were delayed; none were lost.

## Root cause
An expired TLS certificate on the connection to the French invoicing platform. The automatic renewal had failed silently after a DNS change.

## Actions
Certificate expiry is now monitored with an alert 21 days in advance. DNS changes require a second reviewer.
