# Suggest close visible commands on lookup errors

When a `click.Group` invocation names an unknown subcommand, include a `Did you mean 'name'?` hint when the input is sufficiently similar to a registered, visible command. Preserve the existing `No such command` message and exit behavior. Do not suggest hidden commands, and do not add a suggestion when no visible command is sufficiently close.
