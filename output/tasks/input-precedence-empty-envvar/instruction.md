# Allow empty environment-variable values for options

Add an `allow_empty_envvar` boolean argument to `click.Option`, defaulting to `False`. When enabled, an explicitly present environment variable whose value is the empty string must be used as the option value and take precedence over the option default. When disabled, preserve existing behavior and treat an empty environment variable as unset. If the variable is absent, the configured default must still be used.
