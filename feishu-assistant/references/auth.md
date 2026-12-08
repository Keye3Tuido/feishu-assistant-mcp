## 应用与授权

### 创建并发布机器人

1. 登录[飞书开发者后台](https://open.feishu.cn/app)，切到要绑定的企业。在「企业自建应用」中选择「创建企业自建应用」，填写应用名称、说明和图标。已有自建应用可直接进入详情。[官方创建与发布流程](https://open.feishu.cn/document/home/introduction-to-custom-app-development/self-built-application-development-process)
2. 打开「添加应用能力」，添加「机器人」。到「凭证与基础信息」取得 App ID 和 App Secret。机器人和个人 OAuth 共用这个应用。
3. 在「权限管理」开通应用身份权限 `im:message:send_as_bot`，供机器人发送回执。按需开通用户身份权限。只读试用可从 `docx:document:readonly` 和 `offline_access` 开始，项目交付同步需 `docx:document`，双源检索需 `search:docs:read` 和 `search:message`。在「安全设置」把 `http://127.0.0.1:8789/callback` 加为 OAuth 重定向 URL。
4. 在「版本管理与发布」创建版本，将使用者加入可用范围，提交发布。若企业需要管理员审批，等审批通过并确认版本已生效。新增机器人能力或后台权限后，也要发布新应用版本。

### 使用已绑定的私有安装包

解压私有 ZIP 并安装技能后，在技能目录运行：

```bash
chmod 600 assets/private-binding.json
python3 scripts/authorize.py
```

在打开的飞书页面选择目标企业中的本人账号并同意授权。脚本核验企业后将预置的 App ID 和 App Secret 写入本机私有配置，并单独保存该用户的 OAuth 会话。默认申请下文列出的用户权限，可用 `--scope` 指定所需范围。应用须已发布且本人须在可用范围内。若机器上已有其他应用配置或用户会话，使用全新的 `FEISHU_ASSISTANT_CONFIG_PATH` 与 `FEISHU_ASSISTANT_SESSION_PATH`，把同一对路径传给 MCP 和 Hook 安装入口。

授权成功后可用 `binding_status(verify=true)` 核验。私有 ZIP 和解压出的绑定文件都含有 App Secret，请按应用凭证保管。

### 使用 GitHub 公开包绑定自有应用

在解压后的技能目录运行以下命令。首次安装时复制模板，已有私有配置时直接编辑现有文件。

```bash
mkdir -p -m 700 "$HOME/.feishu-assistant"
cp -n assets/app-config.example.json "$HOME/.feishu-assistant/app-config.json"
chmod 600 "$HOME/.feishu-assistant/app-config.json"
```

在私有配置填写 `app_id` 和 `app_secret`。首次绑定可保留模板的 `tenant_key`，OAuth 会在本人核对企业后保存实际值。可用 `FEISHU_ASSISTANT_CONFIG_PATH`、`FEISHU_ASSISTANT_SESSION_PATH` 指定其他私有路径。

在终端启动授权。以下以只读文档为例，每项实际需要的用户权限分别传一个 `--scope`，脚本会请求 `offline_access`。

```bash
python3 scripts/authorize.py --scope docx:document:readonly
```

浏览器打开后，由本人在目标企业和账号下同意授权。终端显示回读的身份和企业标识，核对无误后在终端输入 `绑定` 保存。脚本使用本机回调、随机 state 和 PKCE S256。绑定后可调用 `binding_status(verify=true)`，核对用户身份并检查应用令牌是否可取。机器人实际发信权限由已发布的权限和后续获批回执验证。执行远端写入或发信前按[宿主接入](host-integration.md)安装并核验原生确认 Hook。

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

1. 每次任务读取 `FEISHU_ASSISTANT_SESSION_PATH` 指定的缓存，默认 `~/.feishu-assistant/session.json`。文件仅本人可读写，原子替换，并用选中会话文件对应的 `SESSION.with_suffix('.lock')` 系统锁防止并发刷新。保留有效缓存。
2. 距到期不足 90 秒时，`POST /authen/v2/oauth/token`，用 `grant_type=refresh_token`、`refresh_token`、`client_id/client_secret` 刷新；先持久化新凭证及 `expires_at=当前时间+expires_in`，未返回新 refresh token 则保留原值。
3. 首次登录或补 scope 时，按[用户授权文档](https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code)使用配置中的重定向地址、随机 `state` 和 PKCE S256，同次流程只打开一次授权页。完成首次绑定后，新增授权及发给本人的完成反馈一并取得最终确认。请求当前任务经核实所需的 user scopes，保存返回的实际 scope。
4. 回调仅监听 `127.0.0.1:8789/callback`，核验 Host、路径和 state；同流程保存 `code_verifier`，用相同 redirect_uri 向 `/authen/v2/oauth/token` 兑换。最多等待 600 秒后关闭监听；不循环打开页面或终止其他端口占用进程。
5. `GET /authen/v1/user_info`。首次绑定时按上文验证企业和登录用户。从已有会话执行任务时，核对 `tenant_key` 与配置及缓存一致、`open_id` 与缓存绑定一致后标记 `validated`。身份不符时停止。缺少 scope 时按 API 替代关系核对，必要时一次补授权。
