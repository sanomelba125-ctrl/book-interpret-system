-- V2: Phase-2 增量三表（与 probe_engine/sql/schema_mysql8_phase2.sql 逐列对齐）
-- 不含 CREATE DATABASE / USE，保证 Flyway 可在任意目标 schema 上执行。

CREATE TABLE IF NOT EXISTS compile_jobs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  job_type VARCHAR(32) NOT NULL DEFAULT 'BOOK_COMPILE',
  target_chapters_json JSON NULL,
  status VARCHAR(32) NOT NULL DEFAULT 'QUEUED',
  mode VARCHAR(16) NOT NULL DEFAULT 'offline',
  enable_track2 TINYINT(1) NOT NULL DEFAULT 1,
  agg_prompt_version VARCHAR(64) NOT NULL DEFAULT '',
  force_recompute TINYINT(1) NOT NULL DEFAULT 0,
  total_chapters INT NOT NULL DEFAULT 0,
  completed_chapters INT NOT NULL DEFAULT 0,
  error_message TEXT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  finished_at DATETIME NULL,
  UNIQUE KEY uk_job_task_id (task_id),
  KEY idx_job_book_created (book_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS book_chapters (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  chapter_title VARCHAR(255) NOT NULL DEFAULT '',
  section_count INT NOT NULL DEFAULT 0,
  para_count INT NOT NULL DEFAULT 0,
  char_count INT NOT NULL DEFAULT 0,
  UNIQUE KEY uk_book_chapter_meta (book_id, chapter_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS block_rewrite_diffs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  round_no INT NOT NULL,
  block_id VARCHAR(64) NOT NULL,
  before_content LONGTEXT NOT NULL,
  after_content LONGTEXT NOT NULL,
  unified_diff LONGTEXT NOT NULL,
  targeted_error_types_json JSON NOT NULL,
  added_fact_ids_json JSON NOT NULL,
  degraded_to_quote TINYINT(1) NOT NULL DEFAULT 0,
  changed TINYINT(1) NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_diff_task_round_block (task_id, round_no, block_id),
  KEY idx_diff_task_chap (task_id, chapter_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
