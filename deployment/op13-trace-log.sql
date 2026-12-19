-- Manual additive migration in the existing DPIA Agents MySQL database only.
-- Creates the append-only operation 13 traceability log. No existing table or row is altered.
-- Safe to deploy the code before this runs: until the table exists, log lines are skipped
-- and the traceability view says the log is not available yet.
CREATE TABLE IF NOT EXISTS ae_trace_log (
  id VARCHAR(36) NOT NULL PRIMARY KEY,
  owner_id INT NOT NULL,
  job_id VARCHAR(36) NOT NULL,
  task_id VARCHAR(36) NULL,
  correlation_id VARCHAR(36) NULL,
  step VARCHAR(120) NULL,
  phase VARCHAR(32) NOT NULL,
  tool_id VARCHAR(80) NULL,
  tool_name VARCHAR(120) NULL,
  mcp_execution_id VARCHAR(36) NULL,
  clave_idempotencia VARCHAR(128) NULL,
  status VARCHAR(40) NULL,
  detail JSON NULL,
  digest CHAR(64) NULL,
  created_at DATETIME NOT NULL,
  UNIQUE KEY uq_ae_trace_log_owner_id (owner_id, id),
  INDEX ix_ae_trace_log_job (owner_id, job_id, created_at),
  INDEX ix_ae_trace_log_clave (clave_idempotencia)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
