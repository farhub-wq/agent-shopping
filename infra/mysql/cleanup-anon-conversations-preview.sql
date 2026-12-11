-- 匿名会话清理 · 第一步：只读预览（不修改任何数据）
-- 匿名身份口径与 shop_common.auth.is_anonymous_user 一致：user_id = 'guest' 或 user_id LIKE 'anon-%'。
-- 先执行本文件核对计数，确认无误后再执行 cleanup-anon-conversations-delete.sql。
USE harness_db;

-- 按匿名身份列出会话规模，确认这些都是待清理的访客数据
SELECT user_id,
       COUNT(*) AS conversations,
       MIN(created_at) AS first_created_at,
       MAX(last_message_at) AS last_message_at
FROM conversations
WHERE user_id = 'guest' OR user_id LIKE 'anon-%'
GROUP BY user_id
ORDER BY conversations DESC;

-- 将要删除的各表行数
SELECT 'conversations' AS table_name, COUNT(*) AS rows_to_delete
FROM conversations
WHERE user_id = 'guest' OR user_id LIKE 'anon-%'
UNION ALL
SELECT 'messages', COUNT(*)
FROM messages
WHERE conversation_id IN (
    SELECT id FROM conversations WHERE user_id = 'guest' OR user_id LIKE 'anon-%'
)
UNION ALL
SELECT 'message_archives', COUNT(*)
FROM message_archives
WHERE conversation_id IN (
    SELECT id FROM conversations WHERE user_id = 'guest' OR user_id LIKE 'anon-%'
)
   OR user_id = 'guest' OR user_id LIKE 'anon-%'
UNION ALL
SELECT 'conversation_summaries', COUNT(*)
FROM conversation_summaries
WHERE conversation_id IN (
    SELECT id FROM conversations WHERE user_id = 'guest' OR user_id LIKE 'anon-%'
)
   OR user_id = 'guest' OR user_id LIKE 'anon-%';
