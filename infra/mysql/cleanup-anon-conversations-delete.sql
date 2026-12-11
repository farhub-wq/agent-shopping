-- 匿名会话清理 · 第二步：事务内删除
-- 前置：先执行 cleanup-anon-conversations-preview.sql 核对计数，并确认已做备份。
-- 删除顺序：先子表（消息/归档/摘要），最后会话本身；全部在同一事务内，失败可整体回滚。
-- 不清理 usage_records：那是按用户维度的成本统计，删除会让用量报表与历史对不上。
USE harness_db;

START TRANSACTION;

-- 会话 id 先落到临时表：后续每条 DELETE 都基于同一份快照，避免边删边查导致漏删
CREATE TEMPORARY TABLE tmp_anon_conversations (id VARCHAR(36) PRIMARY KEY);
INSERT INTO tmp_anon_conversations
SELECT id FROM conversations WHERE user_id = 'guest' OR user_id LIKE 'anon-%';

DELETE FROM messages
WHERE conversation_id IN (SELECT id FROM tmp_anon_conversations);
SELECT ROW_COUNT() AS deleted_messages;

DELETE FROM message_archives
WHERE conversation_id IN (SELECT id FROM tmp_anon_conversations)
   OR user_id = 'guest' OR user_id LIKE 'anon-%';
SELECT ROW_COUNT() AS deleted_message_archives;

DELETE FROM conversation_summaries
WHERE conversation_id IN (SELECT id FROM tmp_anon_conversations)
   OR user_id = 'guest' OR user_id LIKE 'anon-%';
SELECT ROW_COUNT() AS deleted_conversation_summaries;

DELETE FROM conversations
WHERE id IN (SELECT id FROM tmp_anon_conversations);
SELECT ROW_COUNT() AS deleted_conversations;

COMMIT;

-- 复核：以下计数都应为 0
-- 注意：MySQL 8 不允许同一条语句里多次引用同一张临时表，这里拆成多条查询。
SELECT COUNT(*) AS remaining_anon_conversations
FROM conversations WHERE user_id = 'guest' OR user_id LIKE 'anon-%';

SELECT COUNT(*) AS remaining_anon_messages
FROM messages WHERE conversation_id IN (SELECT id FROM tmp_anon_conversations);

SELECT COUNT(*) AS remaining_anon_archives
FROM message_archives WHERE conversation_id IN (SELECT id FROM tmp_anon_conversations);

SELECT COUNT(*) AS remaining_anon_summaries
FROM conversation_summaries WHERE conversation_id IN (SELECT id FROM tmp_anon_conversations);
