# Claude Code

Invoke a skill as a slash command. Start a forked review in the background. Use the named agent through the Agent tool,
setting its model and effort where the procedure calls for an override.

For each combined-review panel set the Agent tool's `subagent_type` to `review-panel` and explicitly pass the tier's
mapped `model` and the panel's `effort`, including for the checker panel. For a stakes-dependent role pass the model and
effort for the current stakes on the Agent call.
