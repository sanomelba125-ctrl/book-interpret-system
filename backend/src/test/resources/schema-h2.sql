CREATE TABLE IF NOT EXISTS books (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  book_id VARCHAR(64) NOT NULL,
  title VARCHAR(255) NOT NULL,
  author VARCHAR(128) NOT NULL DEFAULT '',
  copyright_policy VARCHAR(32) NOT NULL DEFAULT 'RESTRICTED_SANDBOX',
  source_path VARCHAR(512) NOT NULL DEFAULT '',
  total_chapters INT NOT NULL DEFAULT 0,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uk_book_id UNIQUE (book_id)
);

CREATE TABLE IF NOT EXISTS book_paragraphs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  section_no INT NOT NULL,
  para_id VARCHAR(64) NOT NULL,
  text CLOB NOT NULL,
  char_len INT NOT NULL DEFAULT 0,
  CONSTRAINT uk_book_para UNIQUE (book_id, para_id)
);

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
  token_usage_json CLOB NULL,
  elapsed_ms BIGINT NOT NULL DEFAULT 0,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uk_task_chapter UNIQUE (task_id, chapter_no)
);

CREATE TABLE IF NOT EXISTS interpretation_blocks (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  seq_no INT NOT NULL,
  block_id VARCHAR(64) NOT NULL,
  block_type VARCHAR(32) NOT NULL,
  content CLOB NOT NULL,
  cited_para_ids_json CLOB NOT NULL,
  short_quotes_json CLOB NOT NULL,
  recall_links_json CLOB NOT NULL,
  degraded_to_quote TINYINT NOT NULL DEFAULT 0,
  rewrite_round INT NOT NULL DEFAULT 0,
  CONSTRAINT uk_task_block UNIQUE (task_id, block_id)
);

CREATE TABLE IF NOT EXISTS critique_cards (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  card_id VARCHAR(64) NOT NULL,
  claim_text CLOB NOT NULL,
  skeleton_json CLOB NOT NULL,
  verdict VARCHAR(32) NOT NULL,
  reasoning CLOB NOT NULL,
  evidences_json CLOB NOT NULL,
  CONSTRAINT uk_task_card UNIQUE (task_id, card_id)
);

CREATE TABLE IF NOT EXISTS compile_jobs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  job_type VARCHAR(32) NOT NULL DEFAULT 'BOOK_COMPILE',
  target_chapters_json CLOB NULL,
  status VARCHAR(32) NOT NULL DEFAULT 'QUEUED',
  mode VARCHAR(16) NOT NULL DEFAULT 'offline',
  enable_track2 TINYINT NOT NULL DEFAULT 1,
  agg_prompt_version VARCHAR(64) NOT NULL DEFAULT '',
  force_recompute TINYINT NOT NULL DEFAULT 0,
  total_chapters INT NOT NULL DEFAULT 0,
  completed_chapters INT NOT NULL DEFAULT 0,
  error_message CLOB NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TIMESTAMP NULL,
  CONSTRAINT uk_job_task_id UNIQUE (task_id)
);

CREATE TABLE IF NOT EXISTS book_chapters (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  chapter_title VARCHAR(255) NOT NULL DEFAULT '',
  section_count INT NOT NULL DEFAULT 0,
  para_count INT NOT NULL DEFAULT 0,
  char_count INT NOT NULL DEFAULT 0,
  CONSTRAINT uk_book_chapter_meta UNIQUE (book_id, chapter_no)
);

CREATE TABLE IF NOT EXISTS block_rewrite_diffs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  chapter_no INT NOT NULL,
  round_no INT NOT NULL,
  block_id VARCHAR(64) NOT NULL,
  before_content CLOB NOT NULL,
  after_content CLOB NOT NULL,
  unified_diff CLOB NOT NULL,
  targeted_error_types_json CLOB NOT NULL,
  added_fact_ids_json CLOB NOT NULL,
  degraded_to_quote TINYINT NOT NULL DEFAULT 0,
  changed TINYINT NOT NULL DEFAULT 1,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uk_diff_task_round_block UNIQUE (task_id, round_no, block_id)
);

CREATE TABLE IF NOT EXISTS book_concepts (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_id VARCHAR(64) NOT NULL,
  book_id VARCHAR(64) NOT NULL,
  seq_no INT NOT NULL DEFAULT 1,
  concept VARCHAR(128) NOT NULL,
  aliases_json CLOB NOT NULL,
  first_chapter_no INT NOT NULL,
  first_para_id VARCHAR(64) NOT NULL,
  brief_def CLOB NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uk_concept_task_name UNIQUE (task_id, concept)
);

CREATE INDEX IF NOT EXISTS idx_book_chapter ON book_paragraphs (book_id, chapter_no);
CREATE INDEX IF NOT EXISTS idx_task_book ON chapter_compile_tasks (book_id, chapter_no);
CREATE INDEX IF NOT EXISTS idx_task_chap_seq ON interpretation_blocks (task_id, chapter_no, seq_no);
CREATE INDEX IF NOT EXISTS idx_card_task_chap ON critique_cards (task_id, chapter_no);
CREATE INDEX IF NOT EXISTS idx_job_book_created ON compile_jobs (book_id, created_at);
CREATE INDEX IF NOT EXISTS idx_diff_task_chap ON block_rewrite_diffs (task_id, chapter_no);
CREATE INDEX IF NOT EXISTS idx_concept_book_task ON book_concepts (book_id, task_id, first_chapter_no, seq_no);
CREATE INDEX IF NOT EXISTS idx_blocks_book_id ON interpretation_blocks (book_id);
CREATE INDEX IF NOT EXISTS idx_cards_book_id ON critique_cards (book_id);
CREATE INDEX IF NOT EXISTS idx_diffs_book_id ON block_rewrite_diffs (book_id);
