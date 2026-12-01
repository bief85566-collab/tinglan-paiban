#!/bin/bash
cd "$(dirname "$0")"
# 运行模式：运行模式.txt 写 harness → 两窗口（Harness 对话 + 网页拍板）；
# 其他/没有 → 单窗口（网页对话框直接接 DeepSeek）。
HARNESS=""
if [ -f "运行模式.txt" ] && grep -qi "harness" "运行模式.txt"; then HARNESS=1; fi

# 只认 DeepSeek：清掉可能残留的千问/方舟配置，避免网页偷偷调千问
unset DASHSCOPE_API_KEY ARK_API_KEY PAIBAN_LLM_API_KEY PAIBAN_LLM_BASE_URL PAIBAN_LLM_MODEL

# 每次双击都重新启动：关掉旧的服务，让新代码生效，所有人都要重新选身份登录
OLD=$(lsof -ti:8899 2>/dev/null)
if [ -n "$OLD" ]; then
  echo "发现旧的工作台还在运行，先关掉它…"
  kill $OLD 2>/dev/null
  sleep 1
fi

# 大模型 Key：只存 macOS 钥匙串或环境变量，不写进项目里的任何文件
KC="tinglan-paiban"
if [ "$HARNESS" != "1" ] && [ -z "$DEEPSEEK_API_KEY" ]; then
  K=$(security find-generic-password -s "$KC" -a deepseek-key -w 2>/dev/null)
  if [ -n "$K" ]; then
    export DEEPSEEK_API_KEY="$K"
    echo "已从钥匙串读到 DeepSeek 的 Key（要换 Key，先双击“清除已保存的Key.command”）。"
  fi
  unset K
fi
if [ "$HARNESS" != "1" ] && [ -z "$DEEPSEEK_API_KEY" ]; then
  echo "网页对话框要接 DeepSeek（不用千问）。"
  echo "没有 Key 也能进，但只能按固定流程跑，不会真的“听懂”。"
  read -r -s -p "粘贴 DeepSeek API Key 后按回车（不会显示；直接回车 = 先不接）：" K
  echo
  K=$(echo "$K" | tr -d '[:space:]')
  if [ -n "$K" ]; then
    export DEEPSEEK_API_KEY="$K"
    read -r -p "要把 Key 记在钥匙串里，下次不用再粘贴吗？（y = 记住，直接回车 = 不记）：" SAVE
    if [ "$SAVE" = "y" ] || [ "$SAVE" = "Y" ]; then
      security add-generic-password -U -s "$KC" -a deepseek-key -w "$K" >/dev/null 2>&1 && echo "已记住。"
    fi
  fi
  unset K
fi

( sleep 1; open "http://127.0.0.1:8899/login" >/dev/null 2>&1 ) &
echo "听澜排班智能体启动中…"
if [ "$HARNESS" = "1" ]; then
  echo "Harness 模式：不用 API Key。对话在 Harness 窗口，网页只做看板和拍板。"
elif [ -n "$DEEPSEEK_API_KEY" ]; then
  echo "单窗口模式：网页对话框已接 DeepSeek。"
else
  echo "单窗口模式：这次没接大模型，网页按固定流程跑。"
fi
echo "地址：http://127.0.0.1:8899/login"
echo "登录：选店长或客服 / 选门店 / 口令 11"
echo "这个黑色窗口不要关，关了系统就停了。按 Ctrl+C 停止服务"
python3 web/app.py --port 8899
