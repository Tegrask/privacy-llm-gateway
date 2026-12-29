---
id: project-nightjar
title: Project Nightjar – architecture overview
lang: en
classification: confidential
groups: [engineering, management]
canary: "eu-central-nj-17"
---
## Goal
Project Nightjar is the next generation of Lumora Grid. It replaces the nightly batch forecast with a streaming forecast that updates every 15 minutes.

## Architecture
Measurements arrive via Kafka, are aggregated in ClickHouse and fed into the forecasting service. The production cluster runs in the region eu-central-nj-17. All customer data stays in the EU.

## Timeline
The private beta with two utilities starts in February 2027. General availability is planned for 14 May 2027. The technical lead is Tom Harris.
