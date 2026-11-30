"""The broadcast side of the spectator (docs/m5-spectator.md 6 - 8).

    machine     the transition tables of the round, game and clock states
    clock       pure timing: move pauses, think-line schedule, phase lengths
    state       broadcast position rows (bc_state, bc_games)
    visibility  the gate: everything sent to a screen passes through here
    views       JSON for REST and WebSocket, built from gate results only
    director    which game the live screen follows (temporary: first live)
    room        the broadcast room thread: computing gate, clock, messages
"""
