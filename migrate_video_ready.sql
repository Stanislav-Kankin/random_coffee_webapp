-- Migration: add video readiness fields
-- Run once on your SQLite database
ALTER TABLE match_participant_states ADD COLUMN video_ready BOOLEAN NOT NULL DEFAULT 0;
ALTER TABLE matches ADD COLUMN jitsi_room_url VARCHAR(512);
