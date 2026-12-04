# 公开民事模拟庭期操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `record_hearing` | revision |
| 2 | `record_hearing` | revision |
| 3 | `record_hearing` | revision |
| 4 | `check_room_conflicts` | conflict_count |
| 5 | `publish_edition` | watermark, published_count |
| 6 | `agenda_page` | edition_id, has_more |
| 7 | `record_hearing` | revision |
| 8 | `record_hearing` | revision |
| 9 | `record_hearing` | revision |
| 10 | `walk_agenda` | hearing_count, pages |
| 11 | `publish_edition` | watermark, published_count |
| 12 | `walk_agenda` | edition_id, pages, complete |
| 13 | `walk_agenda` | edition_id, pages, duplicates |
| 14 | `agenda_facets` | matching_count |
| 15 | `edition_changes` | changed_count |
| 16 | `public_notice` | start_at, revision |
| 17 | `public_notice` | start_at, revision |
| 18 | `notice_position` | position |
| 19 | `notice_position` | position |
| 20 | `publish_edition` | HTTP 422 |
