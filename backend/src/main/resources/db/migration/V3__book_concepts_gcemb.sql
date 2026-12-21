-- V3: 轻量全局概念记忆表（GCEMB <= 80）只读展示表（与 probe_engine/sql/schema_mysql8_phase2.sql 逐列对齐）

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
