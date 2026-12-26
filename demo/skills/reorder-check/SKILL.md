---
name: reorder-check
description: Compare stock with minimum levels and draft a purchase order for what is low.
not_for: questions about single stock levels without ordering (stock-keeper).
owner: team-warehouse
model: haiku
permission: draft
gateways:
  warehouse: [below_min]
  purchasing: [po.draft]
precheck: warehouse.below_min.open
knowledge: [rules.md]
activity: checking reorder levels
keywords: [reorder, nachbestellen, purchase order, bestellung]
---
List products below minimum and draft one purchase order for them with purchasing po.draft.
