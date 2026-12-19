# MCP RAG Agent · Frontend

[首页](../README.md) · [English](../README_EN.md) · [完整部署](../docs/DEPLOY_128GB.md)

## 快速预览

在 `frontend/` 目录使用 Node.js 24 和 npm。

```bash
npm ci --ignore-scripts
npm run demo -- --host 127.0.0.1 --port 5173 --strictPort
```

- [工作台](http://127.0.0.1:5173/)提供模拟会话、引用页图、3D 知识球体、文件和项目组。用 `Ctrl/Cmd + P` 快速跳转。
- [登录页](http://127.0.0.1:5173/?demo=login)展示星轨晶核和流星转场。请使用虚构的账号密码。
- 演示模式只通过 `--mode demo` 启动。页面用内存保存临时状态，刷新即重置。普通开发和正式构建都不会通过 URL 参数开启演示。

## 连接自己的后端

先启动[本地 Django 开发服务](../backend/README.md)，再从 `frontend/` 运行以下命令。

```bash
npm ci --ignore-scripts
npm run dev -- --host 127.0.0.1 --port 5174 --strictPort
```

浏览器打开 [开发页面](http://127.0.0.1:5174/)。[Vite](vite.config.ts) 默认向 `http://127.0.0.1:8000` 转发 `/api` 请求，保留同源会话和 CSRF。用 `MCP_RAG_BACKEND_URL` 指向你信任的开发服务。不要把服务端密钥放进前端环境变量。

## 生产构建

`npm run build` 输出 `dist/`。正式部署由[多阶段镜像](../Dockerfile)统一构建界面，并在同一 HTTPS 来源下提供页面和后端接口。

| 模块 | 职责 |
| --- | --- |
| [App.vue](src/App.vue) | 工作区、导航、会话和主题 |
| [ui](src/ui/) | 星轨晶核、图标与交互动效 |
| [conversation](src/features/conversation/) | 流式回答、引用与步骤时间线 |
| [knowledgeGraph](src/features/knowledgeGraph/) | 立体图谱布局、旋转与筛选 |
| [documents](src/features/documents/) | 文件、项目组与预览 |
| [identity](src/features/identity/) | 登录、首装和安全设置 |
| [models](src/features/models/) | 模型配置与目录选择 |
| [demo](src/demo/) | 纯前端模拟接口和合成内容 |
