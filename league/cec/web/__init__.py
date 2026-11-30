"""The spectator's web server (docs/m5-spectator.md 9 - 10).

Standard library only: http.server with a hand-written RFC 6455 WebSocket,
a QR encoder, static pages without external files. Nothing in this package
reads a table or imports the store: every payload comes from
broadcast/views.py, which only receives values that passed the gate.
"""
