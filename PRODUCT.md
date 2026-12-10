# Product

<!-- impeccable:product-schema 1 -->

## Platform

web (Flask app opened in a browser window on a Windows PC; local only, works offline)

## Users

Engineers and operators at Stellar Kinetics (Muscat, Oman) running real rocket launches (up to 4 rockets per session) and the guests watching them. The operator arms the system and launches each rocket from the console on the launch PC; guests watch the audience screen on any screen on the network. Main screen is a 35-inch wide monitor; laptops, TVs and phones for the audience.

## Product Purpose

LCS STELLAR is the launch console: camera preview and recording, launch control for up to 4 rockets through ESP32 fire relays (ARM → hold-to-launch countdown per rocket → LIFTOFF, ABORT at any time), a program layout the operator chooses (which cameras, how the screen is split) that every audience screen follows, session recording (videos, events, launch times), ESP32 hardware scan and firmware upload, and a system check. No pressure or thrust. Success: the operator launches safely and calmly, and the audience sees a professional live broadcast.

## Positioning

A dedicated launch console for one company's launches, built around its own hardware and safety sequence, not a generic IoT dashboard. Sister product of SFT STELLAR (static-fire tests).

## Brand Commitments

- Product name "LCS STELLAR", company "Stellar Kinetics"; existing logo (assets/logo, teststand/web/static/logo.svg).
- Owner's reference for the level of polish: SpaceX launch / mission-control webcast screens.
- Owner's verdict on the previous UI: identical boxes everywhere, weak colours, no type hierarchy, "does not look like real software".
- Interface language is English; the owner reads English as a second language, so labels stay short and plain.

## Constraints

- Safety behaviour must not change: ABORT always reachable (Esc), hold-to-launch, auto-disarm, relay test only when SAFE, other devices view-only.
- Must work fully offline: fonts and assets are bundled, no CDN.
- Do not add features or restrictions the owner did not ask for.
