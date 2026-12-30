CREATE TABLE studio_cluster (
    singleton TINYINT PRIMARY KEY, cluster_id VARCHAR(48) NOT NULL,
    store_id CHAR(32) NOT NULL, schema_version INT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE jobs (
    id VARCHAR(32) PRIMARY KEY, created BIGINT NOT NULL, state VARCHAR(16) NOT NULL,
    progress INT NOT NULL, message TEXT NOT NULL, plan LONGTEXT, version BIGINT DEFAULT 1,
    INDEX recent(state,created)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE turns (
    seq BIGINT AUTO_INCREMENT PRIMARY KEY, thread CHAR(32) NOT NULL, created BIGINT NOT NULL,
    prompt TEXT NOT NULL, answer TEXT NOT NULL, model VARCHAR(256) NOT NULL,
    attached TINYINT NOT NULL, direction LONGTEXT NOT NULL, job_id VARCHAR(32) UNIQUE,
    INDEX turns_thread(thread,seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE turn_previews (
    turn_seq BIGINT PRIMARY KEY, preview LONGBLOB NOT NULL, thumbnail LONGBLOB NOT NULL
) ENGINE=InnoDB;

CREATE TABLE detached_jobs (job_id VARCHAR(32) PRIMARY KEY)
    ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE SQL SECURITY INVOKER VIEW standalone_jobs AS
    SELECT * FROM jobs WHERE id!='demo' AND state='done'
    AND NOT EXISTS(SELECT 1 FROM turns WHERE job_id=jobs.id)
    AND NOT EXISTS(SELECT 1 FROM detached_jobs WHERE job_id=jobs.id);

CREATE TABLE runs (
    id CHAR(32) PRIMARY KEY, turn_seq BIGINT UNIQUE NOT NULL,
    state VARCHAR(16) NOT NULL, snapshot LONGTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE queue_tasks (
    id CHAR(32) PRIMARY KEY, thread CHAR(32) UNIQUE, seq BIGINT, payload LONGTEXT NOT NULL,
    state VARCHAR(16) NOT NULL, attempt INT NOT NULL DEFAULT 0,
    token CHAR(32), lease DOUBLE NOT NULL DEFAULT 0, ready DOUBLE NOT NULL DEFAULT 0,
    guarded TINYINT NOT NULL DEFAULT 0, reason VARCHAR(80), created DOUBLE NOT NULL,
    settled DOUBLE, INDEX queue_ready(state,ready,lease)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE queue_inputs (
    task CHAR(32), role VARCHAR(32), body LONGBLOB NOT NULL, PRIMARY KEY(task,role)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE queue_checkpoints (
    task CHAR(32), slot VARCHAR(128), step TEXT NOT NULL, data LONGTEXT NOT NULL,
    digest CHAR(64) NOT NULL, created DOUBLE NOT NULL, PRIMARY KEY(task,slot)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE queue_artifacts (
    task CHAR(32), digest CHAR(64), body LONGBLOB NOT NULL, PRIMARY KEY(task,digest)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE queue_calls (
    task CHAR(32), slot VARCHAR(512), fingerprint CHAR(64) NOT NULL, receipt LONGBLOB,
    digest CHAR(64), PRIMARY KEY(task,slot)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE studio_files (
    scope VARCHAR(16), task VARCHAR(32), name VARCHAR(192),
    digest CHAR(64) NOT NULL, body LONGBLOB NOT NULL, PRIMARY KEY(scope,task,name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE profiles (
    owner VARCHAR(128) PRIMARY KEY, content LONGTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TABLE IF NOT EXISTS design_drafts (
    id CHAR(32) PRIMARY KEY, thread CHAR(32) NOT NULL, version BIGINT NOT NULL,
    expires BIGINT NOT NULL, document LONGTEXT, task CHAR(32) UNIQUE,
    INDEX drafts_thread(thread), INDEX drafts_expiry(expires)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
