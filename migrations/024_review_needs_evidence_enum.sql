-- 024 · 审核状态增加 needs_evidence（独立补证态）
--
-- 依赖：002_enums.sql 的 review_state 枚举。
-- 事务约束：ALTER TYPE ... ADD VALUE 在迁移事务中只允许"添加"，不能在本事务内
-- 立刻使用新值；因此本迁移只加枚举值，转换守卫由 025 单独提交后更新。
-- 不新增/修改任何表或现有知识行。

ALTER TYPE public.review_state ADD VALUE IF NOT EXISTS 'needs_evidence';
