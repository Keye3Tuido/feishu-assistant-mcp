## API 入口

使用 `Authorization: Bearer {对应身份的access_token}`；JSON 请求设置 `Content-Type: application/json`。下表保留操作入口，参数、类型限制和完整请求/响应按在线来源读取；优先官方文档及 SDK/CLI 原始实现，不能把 CLI 整理后的字段当作 HTTP 原始响应。飞书文档页可尝试在路径末尾加 `.md` 读取官方 Markdown。

| 能力 | 接口入口 | 在线说明 |
| --- | --- | --- |
| 云文档及知识库联合搜索 | `POST /search/v2/doc_wiki/search`；`query`、`page_size≤20`、`doc_filter/wiki_filter.only_title=false`，续页 `page_token` 在 JSON 中。 | [联合搜索](https://open.feishu.cn/document/server-docs/search-v2/doc_wiki/search) |
| 普通文档标题搜索备用 | `POST /suite/docs-api/search/object`；`search_key/count/offset`；不替代知识库及全文搜索。 | [云文档导航](https://open.feishu.cn/document/server-docs/docs/docs-overview) |
| 个人文档库、Wiki 节点 | `GET /wiki/v2/spaces/my_library`、`GET /wiki/v2/spaces/node_by_token?token=...`；列举/新建用 `/wiki/v2/spaces/{space_id}/nodes` 的 GET/POST。 | [个人文档库及创建流程](https://github.com/larksuite/cli/blob/main/skills/lark-wiki/references/lark-wiki-node-create.md) |
| 云盘文件、目录、素材、元数据及权限 | `/drive/v1`、`/drive/v2` 对应类型 API；元数据用 `POST /drive/v1/metas/batch_query`，旧云盘根目录为 `GET /drive/explorer/v2/root_folder/meta`。 | [官方 API 模型](https://github.com/larksuite/oapi-sdk-python/tree/v2_main/lark_oapi/api) |
| docx 正文、块、标题、格式及素材绑定 | `/docx/v1/documents`；正文 `/raw_content`，精确编辑 `/blocks`；转换 `/documents/blocks/convert`。 | [云文档导航](https://open.feishu.cn/document/server-docs/docs/docs-overview) |
| 电子表格、多维表格及其他文件类型 | 分别使用 `sheets`、`bitable` 等类型对应 API；先查对象、字段和记录 ID，再准备变更。 | [官方 API 模型](https://github.com/larksuite/oapi-sdk-python/tree/v2_main/lark_oapi/api) |
| 通讯录搜索及人员消歧 | `POST /contact/v3/users/search?page_size=30`；`query` 或 `filter.user_ids`；读取 `data.items[].id/meta_data`。 | [人员搜索请求与响应](https://github.com/larksuite/cli/blob/main/shortcuts/contact/contact_search_user.go) |
| 本人单聊及群聊列表 | `GET /im/v1/chats?types=p2p,group&user_id_type=open_id&page_size=100`；按实际 chat_id 定位。 | [会话列表](https://github.com/larksuite/cli/blob/main/skills/lark-im/references/lark-im-chat-list.md) |
| 跨会话消息搜索 | `POST /im/v1/messages/search?page_size=50`；JSON `query/filter`，续页 `page_token` 在查询串。 | [搜索、筛选及分页](https://github.com/larksuite/cli/blob/main/shortcuts/im/im_messages_search.go) |
| 消息原文、会话历史及话题 | `GET /im/v1/messages/mget`（重复 `message_ids` 参数，每批≤50）；历史用 `/im/v1/messages?container_id_type=chat/thread&container_id=...`。 | [原文编码](https://github.com/larksuite/cli/blob/main/shortcuts/im/helpers.go)、[历史及话题](https://github.com/larksuite/cli/blob/main/skills/lark-im/references/lark-im-chat-messages-list.md) |
| 应用令牌及机器人发送 | `POST /auth/v3/tenant_access_token/internal`，JSON `app_id/app_secret`，取响应顶层 tenant_access_token；发送用 `POST /im/v1/messages?receive_id_type=open_id/chat_id`。 | [发送消息及机器人范围](https://open.feishu.cn/document/server-docs/im-v1/message/create) |

“我的文档库”使用 Wiki 个人空间，不能以旧 Drive 根目录代替。先解析真实 space_id 和父节点，再创建；保存返回的 node_token（层级）及 obj_token（底层正文），以 obj_token 写文档。仅创建节点不算正文完成。已知链接可直接解析读取；目录遍历不能代表全部共享文档。
