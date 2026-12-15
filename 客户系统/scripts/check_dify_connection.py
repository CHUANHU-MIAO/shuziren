"""阶段 1：Dify API 连通性检查脚本。

需先设置环境变量 DIFY_BASE_URL、DIFY_API_KEY，并确认对应 Dify 工作流已发布。
示例：
    python 客户系统/scripts/check_dify_connection.py --inputs "{\"project_id\": 1}"

脚本只调用一次已配置的 Dify 工作流，不会创建业务 AI 任务，不会输出 API Key。
"""

import argparse
import json
import sys
from pathlib import Path

CLIENT_ROOT = Path(__file__).resolve().parents[1]
if str(CLIENT_ROOT) not in sys.path:
    sys.path.insert(0, str(CLIENT_ROOT))

from web.config import Config
from web.services.dify_client import DifyClient, DifyError


def main():
    parser = argparse.ArgumentParser(description='检查 Dify 工作流 API 连通性')
    parser.add_argument('--inputs', default='{}', help='传给 Dify 工作流的 JSON 输入')
    parser.add_argument('--workflow-code', default=Config.DIFY_WORKFLOW_CODE, help='用于选择工作流 API Key 的逻辑工作流代码')
    parser.add_argument('--user', default='xmglxtv5-connectivity-check', help='Dify user 标识')
    args = parser.parse_args()
    try:
        inputs = json.loads(args.inputs)
        if not isinstance(inputs, dict):
            raise ValueError('inputs 必须是 JSON 对象')
    except (TypeError, ValueError) as error:
        print(f'inputs 参数错误：{error}')
        return 2
    try:
        client = DifyClient.from_config({
            'DIFY_BASE_URL': Config.DIFY_BASE_URL,
            'DIFY_API_KEY': Config.DIFY_API_KEY,
            'DIFY_WORKFLOW_API_KEYS': Config.DIFY_WORKFLOW_API_KEYS,
            'DIFY_TIMEOUT_SECONDS': Config.DIFY_TIMEOUT_SECONDS,
        }, workflow_code=args.workflow_code)
        result = client.run_workflow(inputs, args.user)
    except DifyError as error:
        print(f'Dify 连通性检查失败：{error}')
        print(f'retryable={error.retryable} code={error.code} status_code={error.status_code}')
        return 1
    print('Dify 连通性检查成功')
    print(f"workflow_run_id={result.get('workflow_run_id')}")
    print(f"status={result.get('status')}")
    print(f"outputs_keys={sorted((result.get('outputs') or {}).keys())}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
