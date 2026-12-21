-- Initialize primary and test databases for Phase 2 development.
-- Application user 'bishe_app' is created by the MySQL entrypoint from MYSQL_USER / MYSQL_PASSWORD.
CREATE DATABASE IF NOT EXISTS book_interpret_probe
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

CREATE DATABASE IF NOT EXISTS book_interpret_test
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

GRANT ALL PRIVILEGES ON book_interpret_probe.* TO 'bishe_app'@'%';
GRANT ALL PRIVILEGES ON book_interpret_test.* TO 'bishe_app'@'%';
FLUSH PRIVILEGES;
