CREATE TABLE tasia_ledger (
    request_id VARCHAR(36) PRIMARY KEY,
    avatar VARCHAR(36) NOT NULL,
    model VARCHAR(220) NOT NULL,
    created BIGINT NOT NULL,
    state VARCHAR(8) NOT NULL,
    held BIGINT NOT NULL,
    micros BIGINT NOT NULL DEFAULT 0,
    charged BIGINT NOT NULL DEFAULT 0,
    prompt_tokens BIGINT NOT NULL DEFAULT 0,
    completion_tokens BIGINT NOT NULL DEFAULT 0
);
CREATE INDEX tasia_history ON tasia_ledger(avatar, created);
