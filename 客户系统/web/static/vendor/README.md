# 前端第三方静态资源（vendor）

本目录用于存放页面运行所需的第三方前端库，全部为**固定版本、随仓库分发**的本地文件。
页面不再引用公网 CDN / Google Fonts，断网或外网被阻断时样式、图标、图表仍可正常加载。

- 下载日期：2026-12-23
- 下载来源：jsDelivr（对应 npm 包固定版本，见下表）
- 使用方式：模板通过 `url_for('static', filename='vendor/...')` 引用；文件保持上游内容，未作修改。
- 升级约定：新增版本时另建版本号目录，同步更新模板引用与本文件，不覆盖旧版本。

## 资源清单

| 包 | 版本 | 许可 | 本地路径（相对 `web/static/`） | 来源 URL |
|---|---|---|---|---|
| Bootstrap | 5.3.2 | MIT（`LICENSE`） | `vendor/bootstrap/5.3.2/css/bootstrap.min.css` | https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css |
| Bootstrap | 5.3.2 | MIT（`LICENSE`） | `vendor/bootstrap/5.3.2/js/bootstrap.bundle.min.js` | https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js |
| Bootstrap Icons | 1.11.3 | MIT（`LICENSE`） | `vendor/bootstrap-icons/1.11.3/font/bootstrap-icons.min.css` | https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css |
| Bootstrap Icons | 1.11.3 | MIT（`LICENSE`） | `vendor/bootstrap-icons/1.11.3/font/fonts/bootstrap-icons.woff2` | https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/fonts/bootstrap-icons.woff2 |
| Bootstrap Icons | 1.11.3 | MIT（`LICENSE`） | `vendor/bootstrap-icons/1.11.3/font/fonts/bootstrap-icons.woff` | https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/fonts/bootstrap-icons.woff |
| ECharts | 5.4.3 | Apache-2.0（`LICENSE`） | `vendor/echarts/5.4.3/echarts.min.js` | https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js |
| Chart.js | 4.4.1 | MIT（`LICENSE.md`） | `vendor/chart.js/4.4.1/chart.umd.min.js` | https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js |

许可文件位置：

- `vendor/bootstrap/5.3.2/LICENSE`（来源 `https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/LICENSE`）
- `vendor/bootstrap-icons/1.11.3/LICENSE`（来源 `https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/LICENSE`）
- `vendor/echarts/5.4.3/LICENSE`（来源 `https://cdn.jsdelivr.net/npm/echarts@5.4.3/LICENSE`）
- `vendor/chart.js/4.4.1/LICENSE.md`（来源 `https://cdn.jsdelivr.net/npm/chart.js@4.4.1/LICENSE.md`）

## 图标字体路径说明

`vendor/bootstrap-icons/1.11.3/font/bootstrap-icons.min.css` 中 `@font-face` 使用相对路径：

- `url("fonts/bootstrap-icons.woff2?dd67030699838ea613ee6dbda90effa6")`
- `url("fonts/bootstrap-icons.woff?dd67030699838ea613ee6dbda90effa6")`

相对于该 CSS 所在目录（`vendor/bootstrap-icons/1.11.3/font/`）解析，即：

- `vendor/bootstrap-icons/1.11.3/font/fonts/bootstrap-icons.woff2`
- `vendor/bootstrap-icons/1.11.3/font/fonts/bootstrap-icons.woff`

## 模板引用位置

- `base.html`：Bootstrap 5.3.2 CSS/JS（`bootstrap.bundle.min.js`，含 Popper）、Bootstrap Icons 1.11.3 CSS。
- `file_viewer.html`：Bootstrap 5.3.2 CSS、Bootstrap Icons 1.11.3 CSS（由原 5.3.0 / 1.10.0 统一升级为本地固定版本）。
- `index.html`、`admin_operations.html`：ECharts 5.4.3。
- `energy_estimate.html`：Chart.js 4.4.1（`chart.umd.min.js`）。
- `login.html`：Bootstrap Icons 1.11.3 CSS + `static/css/login.css`（系统字体栈，不使用 Google Fonts）。

说明：`file_viewer.html` 已移除 `view.officeapps.live.com` 外部 Office 在线预览 iframe（用户确认暂不需要 Office 在线预览）；Office 类型只显示本地下载占位，PDF/图片/TXT/HTML 仍由本地 `/files/raw/<project_id>/<filename>` 内联渲染；查看页样式位于 `static/css/file_viewer.css`，不引用任何外部资源。
