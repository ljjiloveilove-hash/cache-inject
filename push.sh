#!/bin/bash

REMOTE_NAME="cache"          
BRANCH_NAME="main"         
DEFAULT_MSG="routine update"       

echo "========================================="
echo "         自动备份111            "
echo "========================================="

read -p "请输入这次更新的内容（回车默认）: " USER_MSG
echo ""


if [ -z "$USER_MSG" ]; then
    CURRENT_TIME=$(date '+%Y-%m-%d %H:%M:%S')
    COMMIT_MSG="$DEFAULT_MSG - $CURRENT_TIME"
else
    COMMIT_MSG="$USER_MSG"
fi

echo ">>> 当前文件变动情况："
git status --short
echo ""

read -p ">>> 确认提交并推送以上变动？(g/n): " CONFIRM
if [ "$CONFIRM" != "g" ] && [ "$CONFIRM" != "G" ]; then
    echo "操作已取消。"
    exit 0
fi

echo ""
echo ">>> 正在添加文件..."
git add .
if [ $? -ne 0 ]; then
    echo "错误：git add 失败！"
    exit 1
fi

# 6. 提交到本地仓库
echo ">>> 正在提交到本地仓库..."
git commit -m "$COMMIT_MSG"
if [ $? -ne 0 ]; then
    echo "提示：没有新的变动需要提交，或提交失败。"
fi

# 7. 推送到 GitHub
echo ">>> 正在推送到 GitHub ($REMOTE_NAME/$BRANCH_NAME)..."
git push $REMOTE_NAME $BRANCH_NAME

# 8. 检查推送结果
if [ $? -eq 0 ]; then
    echo ""
    echo "========================================="
    echo "   ✅ 完成！代码已成功同步到 GitHub。   "
    echo "========================================="
else
    echo ""
    echo "========================================="
    echo "   ❌ 推送失败，请检查网络或远程配置。   "
    echo "========================================="
    exit 1
fi

# 让窗口停留一会儿（如果双击运行）
read -p "按回车键退出..."