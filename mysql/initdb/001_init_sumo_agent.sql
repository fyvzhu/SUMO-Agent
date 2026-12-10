-- Conceptually rewritten from E_Agent's original 001/002 initialization scripts.
-- Retains a minimal user profile and SUMO persistence; no ecommerce tables or seeds.
-- The Docker entrypoint selects MYSQL_DATABASE before running this script.
-- Defaults are supplied by SQLAlchemy in Python, not by SQL server defaults.
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS users (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
    nickname VARCHAR(100) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS dialogue_states (
    sender_id VARCHAR(128) NOT NULL,
    state_json LONGTEXT NOT NULL,
    PRIMARY KEY (sender_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS simulation_jobs (
    id VARCHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    request_key VARCHAR(64) NOT NULL,
    request_id TEXT NOT NULL,
    network_id VARCHAR(36) NOT NULL,
    status VARCHAR(16) NOT NULL,
    progress VARCHAR(255) NOT NULL,
    parameters_json TEXT NOT NULL,
    error TEXT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    started_at DATETIME NULL,
    finished_at DATETIME NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_sim_job_owner_request UNIQUE (owner_id, request_key),
    UNIQUE (network_id),
    INDEX ix_simulation_jobs_owner_id (owner_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS simulation_networks (
    id VARCHAR(36) NOT NULL,
    owner_id VARCHAR(64) NOT NULL,
    job_id VARCHAR(36) NOT NULL,
    status VARCHAR(16) NOT NULL,
    parameters_json TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    artifacts_json TEXT NOT NULL,
    output_dir TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (job_id),
    INDEX ix_simulation_networks_owner_id (owner_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
