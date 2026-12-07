# 个人维护分支说明

本仓库保留 Inoryu7z/astrbot_plugin_dayflow_life_scheduler 的完整 Git 历史和原许可证。维护默认分支为 main，上游同步以待审 PR 进行。初始上游基线为 16531a6de0cfcbdf062cf7a2adf5e4d7a91dd3ce。

维护改动日期：2026-12-07。原作者、版权和许可证文本保留。本派生版本继续按 MIT 许可证提供。

## 保留的定制

- 在 feibao 的十种普通日常风格下保留自然短甲、按气温活动选择普通袜装、主穿搭连续性，并隔离旧研究缓存。
- 依据同一当前时间选择日程主时段及可靠细分；穿搭只继承已经生效的换装，支持跨午夜，异常细分退回主时段。
- 提供 get_current_life_context(session_id=None, persona_name=None)；保留原完整日程接口，清除旧的当前状态注入。

## 同步上游

1. 首次使用 fork 时启用本仓库的 GitHub Actions。仓库 Settings → Actions → General 中允许 Actions 创建 Pull Requests；若组织策略禁止，改用本地合并后手动开 PR。
2. 在 Actions 选择 Sync upstream for review → Run workflow。该流程仅手动触发，没有定时任务。
3. 工作流读取 .maintenance/upstream.json，抓取上游 main，与当前维护默认分支合并，并分别使用 Python 3.11、3.12 执行 .maintenance/check.py，包括工作区、暂存区与已提交候选差异的空白检查。
4. 冲突或测试失败时停止，不推送候选分支。通过后只推送 sync/upstream-* 分支并创建待审 PR。同一上游提交已有未关闭 PR 时复用其审阅入口。
5. 审阅 PR 并通过检查后再合并。生产实例从维护仓库更新；生产更新和真实成图验收另行执行。

禁止用 git reset --hard upstream/分支 或强制同步 fork 覆盖默认分支，否则会丢失定制。此流程没有自动合并，也不会调用 AstrBot 更新 API。

## 本地验证和冲突处理

在干净的隔离 checkout 运行 python -B .maintenance/check.py。只依赖标准库和 Git，CI 验证 Python 3.11、3.12；本次本地实跑 Python 3.12.14。

如需本地预演同步，先在独立 checkout 运行 python -B .maintenance/sync_upstream.py --local-only。它会创建本地候选分支并测试，不 push 或调用 GitHub API。遇到冲突时，另开工作分支正常 git merge 上游、逐项保留本仓库定制，运行检查后提交 PR，不把旧版本完整文件覆盖到新上游上。

GITHUB_TOKEN 创建的 PR 可能不会触发第二轮 Actions，因此同步工作流在推送前已运行源码检查及回归；CI 的普通 push、pull_request、workflow_dispatch 入口仍保留。

## 配套插件与配置

配套插件为 astrbot_plugin_image_generation，当前联动契约为 get_current_life_context 返回带 selfie_context 的字典或 None。升级两边时要共同验证这个契约。未另建同名工具覆盖插件，避免生图插件重载和配置同步重新注册工具造成执行顺序漂移。

本仓库只保存源码、合成测试和维护流程。个人人设正文、预设提示、参考图片、模型供应商、密钥、聊天和任务记录均在 AstrBot 数据目录；这里不包含它们，也不会在安装时恢复这些个人数据。

保持插件 name、root_dir_name 和配置文件归属不变。发布到个人账号后须同时核对 metadata.yaml 的 repo 和 AstrBot 持久安装来源：market 来源记录可能继续指回原作者仓库，仅改变 Git remote 或 metadata 不保证实际更新源已切换。先备份配置和状态，切换为已验证维护仓库的 URL 安装来源，并回读 dashboard 来源字段。

## 验证范围

合成测试调用实际生产函数；替换网络、框架实例及任务队列，不进行真实生图、不发 QQ、不启动 DayFlow 调度。检查通过只证明所覆盖的契约；真实提供商图像效果和 QQ 回传需另验。
