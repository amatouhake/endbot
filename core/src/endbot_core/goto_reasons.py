"""Player-facing templates for internal navigation end reasons."""

GOTO_REASONS = {
    "too_far": "the destination is too far to walk (at most 64 blocks horizontally and 24 vertically)",
    "no_path": "no safe walking path was found",
    "node_limit": "the walking path search grew too large",
    "read timeout": "the terrain could not be read in time",
    "target moved": "the player kept moving away",
    "target lost": "the player left or changed dimension",
    "stuck": "the Bot could not make progress",
    "timeout": "the walk timed out",
    "died": "canceled by death",
    "disconnected": "canceled because the Bot disconnected",
    "dimension changed": "canceled by dimension change",
    "controller timed out": "lost contact with the Endbot plugin",
    "mining started": "canceled by mining",
    "container opened": "canceled because a container opened",
}
