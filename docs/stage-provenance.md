# 阶段方法来源

原始输入为同一用户工作区中的 DemoVideo 仓库。这里保留其阶段方法和字段语义，
不带入旧项目的模型 SDK、服务器 runner、完整应用或凭据。没有抓取外部项目源码。

| 本包阶段 | 原 repo 方法来源 | 调整 |
| --- | --- | --- |
| product_analysis | server/demoshot/skills/product-analysis/SKILL.md v1.3.1 与同目录 feature-selection/SKILL.md v1.0.0 | 合并证据分析、功能选择、目标/受众与介绍方式为一次成果审阅；先检查 Web 访问与登录 |
| feature_selection（仅旧 v1） | 同目录 feature-selection/SKILL.md v1.0.0 | 仅为保留旧项目定义与历史提供兼容，不在新主流程中执行 |
| story_design | 同目录 story-design/SKILL.md v1.2.0 及 feature.txt/scenario.txt | 合并为按 mode 读取的同一阶段 guidance |
| shot_script | 同目录 shot-script/SKILL.md v1.1.0 | 保留 direction/recording_script 的职责分离 |
| material_preparation | 同目录 material-preparation/SKILL.md v3.9.0 | 保留真实动作、原片、时间映射、局部修复；不依赖内部子 Agent 调度 |
| video_production | 同目录 video-production/SKILL.md v1.1.0 | 保留动作驱动节奏、音画同步、可编辑源文件与检查 |

字段参考 server/demoshot/models.py 中 Analysis、FeatureSelection、ScenarioDesign、
Scene、ShotDirection、RecordingScript、StoryPlan 与 VideoDelivery；新包使用明确的
JSON schema 子集，不要求旧 Pydantic 模型、项目数据库或审批实现存在。

guidance 通过 stage claim/guide 返回；可运行协议由本包维护。旧方法中的 save_story、
complete_work、prepare_material_tasks 等内部工具名不继续作为可调用能力。
