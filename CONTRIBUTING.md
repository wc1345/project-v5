# 一起改这个库

## 一、先把人加进来

仓库主人在网页上操作：**Settings → Collaborators → Add people** → 填同学的 GitHub 用户名 → Add。

对方会收到一封邀请邮件，点接受。接受之后就有写权限，能直接 push 到这个库。

（公开库谁都能看、能 fork，但**不能直接推**——推要有权限，也就是这一步。）

## 二、第一次拉下来

```bash
git clone git@github.com:wc1345/project-v5.git
cd project-v5
```

没有配 SSH key 的用 HTTPS：

```bash
git clone https://github.com/wc1345/project-v5.git
```

拉下来第一件事，设自己的名字，不然提交记录显示的是别人的：

```bash
git config --global user.name "你的名字"
git config --global user.email "你的邮箱"
```

## 三、改完怎么交

```bash
git pull          # 先拿一下别人的改动
git add -A        # 把改动放进暂存区
git commit -m "改了哪儿，一句话"   # 存一个快照
git push          # 发到 GitHub
```

四个命令里，`git status` 在哪一步都能敲，看当前是什么状态。

## 四、push 被拒了

看到 `rejected` / `non-fast-forward`，是别人比你先推了。别慌：

```bash
git pull --rebase
git push
```

`--rebase` 的意思是把你自己的提交挪到别人的后面，历史是一条直线。

## 五、两个人改了同一个文件

`git pull` 会报 conflict，文件里会出现这样几行：

```
<<<<<<< HEAD
你写的内容
=======
别人写的内容
>>>>>>> xxx
```

打开那个文件，把标记删掉、留下想要的内容、保存，然后：

```bash
git add -A
git commit -m "合并冲突"
```

## 六、别做的三件事

- **别 `git push --force`** —— 会把别人已经推上去的提交冲掉
- **别 `git add -f` 传 `.env` `data/` `models/`** —— 密钥、数据、模型都不进库（`.gitignore` 已经挡住）
- **改之前先 `git pull`** —— 忘了这一步，后面就得处理冲突
