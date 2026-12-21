# Billing input bound

Model input cost is reserved using the serialized normalized message byte count
as a conservative token upper bound, with a 1 MiB maximum. This avoids depending
on provider-specific tokenizers before dispatch; inputs beyond the bound are
rejected before the provider call. The selected price rates and fee policy are
copied into each model attempt so price changes do not rewrite prior accounting.

Tenant-row locking serializes balance and monthly-budget reservations. Unresolved
provider outcomes retain budget exposure but release credit reservations only
when failure is known; successful known usage settles the credit reservation
with the step result in the same transaction.
