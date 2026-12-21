-- MySQL 8.0 生产对齐建表脚本（探针阶段与后续 Spring Boot 业务端共用）
CREATE DATABASE IF NOT EXISTS book_interpret_probe
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

USE book_interpret_probe;

CREATE TABLE IF NOT EXISTS books (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  book_id VARCHAR(64) NOT NULL,
  title VARCHAR(255) NOT NULL,
  author VARCHAR(128) NOT NULL DEFAULT '',
  copyright_policy VARCHAR(32) NOT NULL DEFAULT 'RESTRICTED_SANDBOX',
  source_path VARCHAR(512) NOT NULL DEFAULT '',
  total_chapters INT NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_book_id (book_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS book_paragraphs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  section_no INT NOT NULL,
  para_id VARCHAR(64) NOT NULL,
  text LONGTEXT NOT NULL,
  char_len INT NOT NULL DEFAULT 0,
  UNIQUE KEY uk_book_para (book_id, para_id),
  KEY idx_book_chapter (book_id, chapter_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS chapter_compile_tasks (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
  key_parse VARCHAR(64) NOT NULL DEFAULT '',
  key_gen VARCHAR(64) NOT NULL DEFAULT '',
  key_eval VARCHAR(64) NOT NULL DEFAULT '',
  key_agg VARCHAR(64) NOT NULL DEFAULT '',
  faithfulness_score DOUBLE NULL,
  completeness_score DOUBLE NULL,
  conciseness_ratio DOUBLE NULL,
  rewrite_rounds INT NOT NULL DEFAULT 0,
  token_usage_json JSON NULL,
  elapsed_ms BIGINT NOT NULL DEFAULT 0,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uk_task_chapter (task_id, chapter_no),
  KEY idx_task_book (book_id, chapter_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS interpretation_blocks (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  seq_no INT NOT NULL,
  block_id VARCHAR(64) NOT NULL,
  block_type VARCHAR(32) NOT NULL,
  content LONGTEXT NOT NULL,
  cited_para_ids_json JSON NOT NULL,
  short_quotes_json JSON NOT NULL,
  recall_links_json JSON NOT NULL,
  degraded_to_quote TINYINT(1) NOT NULL DEFAULT 0,
  rewrite_round INT NOT NULL DEFAULT 0,
  UNIQUE KEY uk_task_block (task_id, block_id),
  KEY idx_task_chap_seq (task_id, chapter_no, seq_no),
  KEY idx_blocks_book_id (book_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS critique_cards (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  card_id VARCHAR(64) NOT NULL,
  claim_text TEXT NOT NULL,
  skeleton_json JSON NOT NULL,
  verdict VARCHAR(32) NOT NULL,
  reasoning TEXT NOT NULL,
  evidences_json JSON NOT NULL,
  UNIQUE KEY uk_task_card (task_id, card_id),
  KEY idx_card_task_chap (task_id, chapter_no),
  KEY idx_cards_book_id (book_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
