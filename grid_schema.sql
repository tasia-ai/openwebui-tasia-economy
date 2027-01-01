CREATE TABLE IF NOT EXISTS tasia_holds (
  request_id CHAR(36) PRIMARY KEY,
  avatar CHAR(36) NOT NULL,
  escrow CHAR(36) NOT NULL,
  treasury CHAR(36) NOT NULL,
  model VARCHAR(220) NOT NULL,
  created BIGINT NOT NULL,
  state VARCHAR(8) NOT NULL,
  held BIGINT NOT NULL,
  micros BIGINT NOT NULL DEFAULT 0,
  charged BIGINT NOT NULL DEFAULT 0,
  daily_free INT NOT NULL,
  monthly_free INT NOT NULL,
  prompt_tokens INT NOT NULL,
  completion_tokens INT NOT NULL,
  input_rate BIGINT NOT NULL,
  output_rate BIGINT NOT NULL,
  discount INT NOT NULL,
  KEY avatar_usage (avatar,created),
  KEY recovery (state,created)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS tasia_sync (
  avatar CHAR(36) PRIMARY KEY,
  revision CHAR(36) NOT NULL,
  attempted BIGINT NOT NULL DEFAULT 0,
  KEY delivery (attempted)
) ENGINE=InnoDB;
