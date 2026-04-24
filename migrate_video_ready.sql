-- Migration: add video_ready to match_participant_states
-- Run once on your SQLite database
ALTER TABLE match_participant_states ADD COLUMN video_ready BOOLEAN NOT NULL DEFAULT 0;
