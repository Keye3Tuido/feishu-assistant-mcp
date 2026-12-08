## 应用与授权

### 首次绑定

1. 在飞书开放平台选择目标企业的自建应用，启用机器人能力，开通当前任务所需权限，添加 OAuth 重定向地址 `http://127.0.0.1:8789/callback`，发布应用。将需要使用机器人的用户纳入应用可用范围。该机器人与用户 OAuth 使用同一个应用。
2. 将[配置模板](../assets/app-config.example.json)复制为 `~/.feishu-doc-assistant-portable/app-config.json`，文件权限设为仅本人可读写。用应用的 App ID 和 App Secret 填写 `app_id`、`app_secret`。`tenant_key` 填所绑定企业的标识，可从首次本人 OAuth 后的 `GET /authen/v1/user_info` 返回中取得。写入前请本人确认登录的是目标企业。自定义文件路径可设置 `FEISHU_PORTABLE_CONFIG_PATH`。
3. 在当前对话列明目标企业、应用和所需权限，经用户确认后打开飞书授权页，由用户本人完成首次 OAuth。按下文核对 `state`、兑换令牌并回读 `user_info`。将验证过的 `app_id`、`identity.name/open_id/tenant_key`、`tokens.access_token/refresh_token/expires_at/scope` 和 `validated: true` 写入私有会话文件。首次绑定的结果在当前对话说明。完成绑定后，业务写入、发信及补授权按确认与回执规则办理。
4. 用一次只读查询确认账号和企业。使用飞书写入与发信前，按[宿主接入](host-integration.md)安装并核验 Hook。业务消息及自动反馈通过此应用的机器人发送。

更换应用或企业时，更新本机配置并重新走本人 OAuth，为新绑定生成同应用的 `open_id` 和会话缓存。换绑前核对旧应用未结批次，按实际结果处理后再切换。保管真实凭证与令牌时使用本机私有文件或凭据存储。

按执行身份配置权限，无需 tenant/user 对称：user 用于本人资料和文件，tenant 仅用于机器人发信。以下为常用授权范围，其他对象/API 按官方要求核对，保留后台已有权限。应用权限须开通并发布，user 权限还需本人 OAuth；后台导出不证明已发布或已写入令牌，刷新不会自动增加 scope。当前不申请个人身份发信权限。

```json
{
  "scopes": {
    "tenant": [
      "im:message:send_as_bot"
    ],
    "user": [
      "contact:user:search",
      "docs:document.media:download",
      "docs:document.media:upload",
      "docx:document",
      "docx:document.block:convert",
      "docx:document:readonly",
      "drive:drive",
      "im:chat:read",
      "im:message.group_msg:get_as_user",
      "im:message.p2p_msg:get_as_user",
      "im:message:readonly",
      "offline_access",
      "search:docs:read",
      "search:message",
      "wiki:node:create",
      "wiki:node:read",
      "wiki:node:retrieve",
      "wiki:space:read",
      "wiki:wiki:readonly"
    ]
  }
}
```

1. 每次任务读取 `FEISHU_PORTABLE_SESSION_PATH` 指定的缓存，默认 `~/.feishu-doc-assistant-portable/session.json`。文件仅本人可读写，原子替换，并用选中会话文件对应的 `SESSION.with_suffix('.lock')` 系统锁防止并发刷新。保留有效缓存。
2. 距到期不足 90 秒时，`POST /authen/v2/oauth/token`，用 `grant_type=refresh_token`、`refresh_token`、`client_id/client_secret` 刷新；先持久化新凭证及 `expires_at=当前时间+expires_in`，未返回新 refresh token 则保留原值。
3. 首次登录或补 scope 时，按[用户授权文档](https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code)使用配置中的重定向地址、随机 `state` 和 PKCE S256，同次流程只打开一次授权页。完成首次绑定后，新增授权及发给本人的完成反馈一并取得最终确认。请求当前任务经核实所需的 user scopes，保存返回的实际 scope。
4. 回调仅监听 `127.0.0.1:8789/callback`，核验 Host、路径和 state；同流程保存 `code_verifier`，用相同 redirect_uri 向 `/authen/v2/oauth/token` 兑换。最多等待 600 秒后关闭监听；不循环打开页面或终止其他端口占用进程。
5. `GET /authen/v1/user_info`。首次绑定时按上文验证企业和登录用户。从已有会话执行任务时，核对 `tenant_key` 与配置及缓存一致、`open_id` 与缓存绑定一致后标记 `validated`。身份不符时停止。缺少 scope 时按 API 替代关系核对，必要时一次补授权。
