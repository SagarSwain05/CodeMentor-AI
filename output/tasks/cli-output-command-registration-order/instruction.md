# Make group command help ordering configurable

Add a `sort_commands` boolean argument to `click.Group`, defaulting to `True`. With the default, command names in help remain alphabetically sorted. When set to `False`, list commands in the order they were registered. Do not change command invocation or the ordering of options.
