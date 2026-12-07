# Codex 客户端会话接续验证

日期：2026-11-30（Asia/Shanghai）。范围：验证当前 Windows 桌面客户端能否由本地程序向已有会话投递消息并启动新一轮；不修改制作工作流、不执行视频制作。

## 结论

**当前机器、当前客户端已验证可行。** 一个由 Codex 启动并继承合法会话环境的独立本地进程，可以经客户端内置 app-tools IPC 向已结束执行的原会话发送消息；该会话自动开始新一轮并回复。

不需要原 Agent 无限等待，也不需要远程服务或模拟鼠标键盘。但本次使用的是随客户端发布的内部 app-tools 协议，不能据此承诺其他版本、其他客户端或普通外部 Shell 都可直接调用。

最初验证仅为可行性实验。后续已接入 DemoVideoMaker 的 Web 确认按钮；
接口、故障语义和客户端边界见 [宿主集成](host-integration.md)。

## 实现后的验收（2026-11-30）

- 52 项测试全部通过，包括真实 Chromium 编辑与单次确认、真实录制→处理→渲染→导出。
- 浏览器单次确认测试使用可观测假宿主：没有先点击保存，修改直接落盘并批准，
  投递到绑定会话一次，下一阶段读取修改后的内容。
- 新版 CodexAdapter 实际只读探测返回 ready，并通过打包 Node helper 发送隔离探测消息；
  原有专用测试会话从 idle 进入新一轮，回复 DVM_ADAPTER_INTEGRATION_OK。
- 页面业务事务和真实客户端传输分别验收；没有在正式制作项目上触发自动继续。
- 两份 Skill 通过校验。未验证 Copilot 或其他 Codex 版本的兼容性。

## 环境与来源

- PATH 中 CLI：codex-cli 0.153.4。
- 当前桌面应用实际使用的 CLI：codex-cli 0.163.0-alpha.10.2。不能以 PATH 版本替代桌面版本作兼容性判断。
- 内置插件：codex-app-tools 0.1.6。
- 本地代码来源：~/.codex/plugins/cache/openai-bundled/codex-app-tools/0.1.6/server.mjs。
- 该插件通过 CODEX_APP_TOOLS_PIPE_PATH 连接本地命名管道，使用长度前缀 JSON-RPC，动态发现 tools/list 并通过 tools/call 调用宿主工具。
- 诊断程序不打印或导出真实管道地址，不读取账号凭据，不开放任意宿主工具调用入口。

## 已执行的实验

### 1. 客户端内置工具投递

向已有专用测试会话发送一个仅需回复标记的消息。原会话结束后可开始新一轮，返回 CODEX_THREAD_RESUME_OK。

这一步只证明 Agent 内部工具可以路由消息，不足以证明外部工作台可接入。

### 2. 独立本地程序投递

运行 .test-artifacts/codex-host-probe.mjs，使用真实继承的 Codex 环境连接内置 IPC。

- tools/list 实际返回 send_message_to_thread。
- tools/call 将受用户授权的无副作用验证消息投递到专用测试会话。
- 原会话开启新一轮，返回 CODEX_LOCAL_BRIDGE_OK。

该进程只处理协议，不调用模型、不运行制作任务。

### 3. 已结束原会话的自接续

让专用测试会话执行 --schedule-self。诊断程序读取该会话真实的 CODEX_THREAD_ID，启动隐藏的独立进程后立即返回。

1. Agent 回复 TEST_SCHEDULED 并结束当前轮；实际状态变为 idle。
2. 独立进程在启动约 20 秒后向同一个会话投递测试消息。
3. 原会话开始另一轮，返回 CODEX_SELF_RESUME_OK。

这一步验证了关键条件：不是另一个持续工作的 Agent 在等待，也不是将历史复制到新会话，而是独立本地进程接续既有会话。

## 公开 App Server 路径的检查

[官方 App Server 文档](https://developers.openai.com/codex/app-server) 描述 thread/resume、turn/start 和 stdio/WebSocket/Unix socket 传输，并将 WebSocket 传输标为 experimental/unsupported。

当前桌面进程没有观察到可供本次使用的 TCP 监听入口，默认 app-server-control socket 文件也不存在。

- PATH CLI 的 daemon version 报告 daemon 生命周期仅支持 Unix。
- 桌面随附 CLI 的 daemon version 尝试默认控制 socket，连接失败，Windows 错误 10050。

因此没有把启动一个新的 codex app-server 当作“连接当前桌面会话”的证据，也没有更改桌面启动参数、重启客户端或开启远程控制。

这些失败不否定内置 IPC 路径的成功，但两条路径不能混为一谈。

## 若接入制作工作台，需要补的部分

1. **绑定**：Agent 创建项目/打开工作台时记录明确的宿主类型、hostId、threadId，并向本地桥接层提供本次合法连接上下文。普通 Shell 未必具有这些环境变量。
2. **触发**：Web 确认成功提交数据库后，生成一条指定项目和确认修订的继续请求，由桥接层投递到绑定会话。
3. **权限**：沿用工作台鉴权和来源检查，固定允许的操作与目标；不能把整个 tools/call 暴露给网页。只有真实用户确认或明确授权的动作才触发消息。
4. **幂等与失败**：以确认修订绑定唯一投递请求。重复点击不重复发送；超时结果不确定时避免盲目重投。失败保留“已确认、待执行”，显示手动恢复入口。
5. **生命周期**：客户端重启后连接上下文可能变化，需要重新绑定；不能假设旧管道地址永久有效。
6. **兼容性**：探测实际桌面版本和工具 schema，内部协议变化时明确禁用桥接并回退，不静默猜测接口。
7. **会话状态**：本次验证了 idle 会话。正在执行、审批等待、取消和客户端退出等情况尚需单独测试，不能擅自打断其他任务。

## 未验证项

- 真实 Web 点击、确认版本和消息投递的端到端绑定。
- 客户端完全退出、重启后的重绑定。
- 忙碌会话的排队/steer 行为及重复投递处理。
- 其他机器、操作系统与发行版本。

仅生成诊断脚本及此记录，并向专用测试会话投递无副作用消息；未创建视频项目、安装能力、录制、发布或改动生产实现。
