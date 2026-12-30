# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- Pomodoro timers in voice channels, with a bell, a card with buttons, and the channel status.
- Focus statistics per member and a leaderboard.
- Optional presence check.

### Changed
- Docker Compose keeps the database in `/data/pomobell.db` and ignores `POMOBELL_DB` from `.env`. A
  deployment that had set another file under `/data` starts on an empty database until the path of
  that file is written in `compose.yaml`.
