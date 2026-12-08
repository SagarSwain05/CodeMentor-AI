# Add command aliases to groups

Allow a `click.Group` to receive an optional `command_aliases` mapping from alternate command names to registered canonical command names. Invoking an alias must resolve and run the canonical command, including its arguments and callback. Canonical command names remain the only names displayed in help. A mapping to an unregistered command must not resolve. Existing behavior and command lookup take priority when a name is already registered.
