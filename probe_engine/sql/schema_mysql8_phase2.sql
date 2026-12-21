-- MySQL 8.0 Phase 2 增量建表脚本（与 schema_mysql8.sql 配合使用，幂等可重复执行）
CREATE DATABASE IF NOT EXISTS book_interpret_probe
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

USE book_interpret_probe;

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
  KEY idx_diff_task_chap (task_id, chapter_no),
  KEY idx_diffs_book_id (book_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS book_concepts (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  seq_no INT NOT NULL DEFAULT 1,
  concept VARCHAR(128) NOT NULL,
  aliases_json JSON NOT NULL,
  first_chapter_no INT NOT NULL,
  first_para_id VARCHAR(64) NOT NULL,
  brief_def TEXT NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_concept_task_name (task_id, concept),
  KEY idx_concept_book_task (book_id, task_id, first_chapter_no, seq_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 对齐 Flyway V4__phase4_audit_indexes.sql：幂等补建按 book_id 索引（用于删除/审计）
SET @has_idx_blocks := (
  SELECT COUNT(*) FROM information_schema.statistics
  WHERE table_schema = DATABASE()
    AND table_name = 'interpretation_blocks'
    AND index_name = 'idx_blocks_book_id'
);
SET @sql_idx_blocks := IF(
  @has_idx_blocks = 0,
  'CREATE INDEX idx_blocks_book_id ON interpretation_blocks (book_id)',
  'SELECT 1'
);
PREPARE stmt_idx_blocks FROM @sql_idx_blocks;
EXECUTE stmt_idx_blocks;
DEALLOCATE PREPARE stmt_idx_blocks;

SET @has_idx_cards := (
  SELECT COUNT(*) FROM information_schema.statistics
  WHERE table_schema = DATABASE()
    AND table_name = 'critique_cards'
    AND index_name = 'idx_cards_book_id'
);
SET @sql_idx_cards := IF(
  @has_idx_cards = 0,
  'CREATE INDEX idx_cards_book_id ON critique_cards (book_id)',
  'SELECT 1'
);
PREPARE stmt_idx_cards FROM @sql_idx_cards;
EXECUTE stmt_idx_cards;
DEALLOCATE PREPARE stmt_idx_cards;

SET @has_idx_diffs := (
  SELECT COUNT(*) FROM information_schema.statistics
  WHERE table_schema = DATABASE()
    AND table_name = 'block_rewrite_diffs'
    AND index_name = 'idx_diffs_book_id'
);
SET @sql_idx_diffs := IF(
  @has_idx_diffs = 0,
  'CREATE INDEX idx_diffs_book_id ON block_rewrite_diffs (book_id)',
  'SELECT 1'
);
PREPARE stmt_idx_diffs FROM @sql_idx_diffs;
EXECUTE stmt_idx_diffs;
DEALLOCATE PREPARE stmt_idx_diffs;
