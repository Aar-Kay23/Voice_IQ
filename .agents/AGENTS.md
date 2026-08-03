# Agent Rules

## Always Read Full Files Before Editing

Always use the `view_file` tool to read the complete contents of a file (especially configuration files like `.env`, `package.json`, etc.) before attempting to modify or append to it. 

You must not assume the state of a file based on partial snippets or assumptions. This prevents adding duplicate configuration keys, destroying existing valid data, or hallucinating the state of a file based on partial context.
