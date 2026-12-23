-- A cleanup pass can only complete the generation whose speaker prefix it drained.
ALTER TABLE withdrawals ADD COLUMN cleanup_generation INTEGER NOT NULL DEFAULT 0;
