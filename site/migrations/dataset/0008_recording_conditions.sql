ALTER TABLE tracks ADD COLUMN device_class TEXT CHECK (device_class IN ('phone','tablet','laptop','desktop','other'));
ALTER TABLE tracks ADD COLUMN room_noise TEXT CHECK (room_noise IN ('quiet','moderate','loud'));
