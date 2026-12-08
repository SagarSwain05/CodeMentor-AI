# Add Unicode normalization to choice parameter types

Extend `click.Choice` with an optional `unicode_normalization` argument. Accept `None` (the default), `NFC`, `NFD`, `NFKC`, or `NFKD`. Normalize both declared choices and candidate values consistently before applying the existing context token normalization and case-sensitivity rules. The original declared choice must still be returned when a candidate matches. Reject any other non-`None` value with `ValueError`. Default behavior and `to_info_dict()` output must remain unchanged unless normalization was explicitly configured.
