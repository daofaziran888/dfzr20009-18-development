# 非遗工坊传承平台

非遗传承人、大师和学员在工坊传承平台中管理谱系关系、技艺步骤与授徒考核，确保手工技艺按代际脉络完整传承。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 工坊名录 | `workshop` | 工坊 | 工坊名称、所属流派、创办年份 |
| 谱系脉络 | `lineage` | 谱系节点 | 师承关系、代际层数、入门年份 |
| 技艺步骤 | `technique` | 技艺条目 | 工序名称、使用工具、标准时长 |
| 授徒记录 | `apprentice` | 授徒档案 | 学员姓名、入门时间、所学技艺 |
| 作品收录 | `artifact` | 作品 | 作品名称、创作年份、所用技法 |
| 展览排期 | `exhibition` | 展项 | 展览名称、展期起止、参展作品 |
| 评级申报 | `review` | 申报材料 | 申报级别、技艺类别、推荐单位 |
| 传承经费 | `funding` | 经费记录 | 拨款来源、金额、用途说明 |
| 培训课程 | `training` | 课程 | 课程名称、授课师傅、学时安排 |
| 考核评估 | `assessment` | 考核记录 | 考核项目、参评学员、评分结果 |
| 媒体报道 | `media` | 报道记录 | 媒体名称、报道标题、发布时间 |
| 档案归档 | `archive` | 档案 | 档案分类、存放位置、密级标识 |
| 交流访问 | `exchange` | 交流记录 | 来访单位、交流主题、接待日期 |
| 技艺对比 | `comparison` | 对比记录 | 对比对象、差异要点、参考流派 |
| 原料采购 | `material` | 采购记录 | 原料名称、产地来源、采购数量 |
| 工具养护 | `tool_maintenance` | 养护记录 | 工具名称、养护方式、养护周期 |
| 成果发布 | `publish` | 发布记录 | 成果类型、发布平台、发布日期 |
| 社区推广 | `community` | 推广活动 | 活动名称、受众群体、举办日期 |

## 课材付款回执与领料

传承经费页新增「上传课程报账文件」入口：上传的 `CSV` 或 `JSON` 付款文件逐行入账，
把**经手人**与**实付金额**记入实付回执，培训课程页据此核对并确认定额领料。

文件列名（中英文均可）：`凭证号`、`申请编号`、`经手人`、`实付金额`、`实付时间`、
`用途`、`课程ID`、`请领单号`。`凭证号` 是幂等键，同一张付款凭证重复上传只记一次。

| 接口 | 说明 |
| --- | --- |
| `POST /api/funding/payment-imports` | 上传报账文件（`file_name` + `content`/`rows`） |
| `GET /api/funding/payment-imports[/{id}]` | 导入批次与逐行结果 |
| `GET /api/funding/payment-receipts[/{id}]` | 实付回执列表 / 单条 |
| `GET /api/funding/payment-receipts/{id}/trace` | 复查款项转为可领额度或退款的全过程 |
| `POST /api/funding/payment-receipts/{id}/actions` | `重认款项`、`原路退款`、`确认领料`、`确认配送` |
| `GET /api/training/{id}/payment-todo` | 课程待办：可直接领料的回执 + 待付款请领单 |
| `POST /api/training/{id}/payment-actions` | 课程端 `确认领料`、`确认配送` |
| `GET/POST /api/training/material-requisitions` | 课材请领单查询 / 登记 |
| `POST /api/training/material-requisitions/{id}/actions` | 请领单 `确认领料`、`确认配送` |

关键业务约束：

- **去重**：同一凭证号只入账一次，重复上传记为「已跳过」，不重复记实付金额。
- **中断保留**：报账文件逐行落库，单行失败或上传中断不影响已入账回执；已入账结果保留
  实付时间与本次文件，批次保留失败原因。
- **人工隔离**：归属申请已撤回/未生效时，新入账标记为「待财务人工处理」，
  `可用核销=false`，不进入课程可用额度，只能由财务重认或退款。
- **重认/退款**：财务凭经办人与授权依据，把待处理款项重认到真实课材请领单，或按银行
  程序原路退回；原申请一旦让渡，即使迟到确认也不再恢复可用核销。
- **领料**：只能对已入账且金额覆盖请领单定额的实付回执确认领料；新请领单在拿到支款
  凭据前不能领料，到账不足时须另付差额。
- **配送**：同班同用途课材只配送一趟，重复配送会被拒绝。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 课材回执/请领单是挂在经费与培训下的附属台账，不单独计入业务模块数。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
