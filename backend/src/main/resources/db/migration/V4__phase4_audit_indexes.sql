-- V4: Phase-4 审计二级索引（优化按 book_id 级联删除与看板聚合查询）

CREATE INDEX idx_blocks_book_id ON interpretation_blocks (book_id);
CREATE INDEX idx_cards_book_id ON critique_cards (book_id);
CREATE INDEX idx_diffs_book_id ON block_rewrite_diffs (book_id);
