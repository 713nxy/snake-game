import chromadb
import re
import gradio as gr
from zhipuai import ZhipuAI

# ==========================================
# 第一部分：初始化向量数据库 (ChromaDB)
# ==========================================
persistentclient = chromadb.PersistentClient("./db")
collection = persistentclient.get_or_create_collection(name="my_collection1")


def init_database():
    """初始化数据库：仅在数据库为空时解析并存入数据，避免重复插入"""
    if collection.count() == 0:
        print("数据库为空，开始解析文本并存入...")
        file_path = "2026年爱知·名古屋亚运会.txt"
        documents, ids, metadatas = [], [], []

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line: continue

                    match = re.match(r'^(\d+)\.\s*(.*)', line)
                    if match:
                        idx = match.group(1)
                        text = match.group(2)
                        documents.append(text)
                        ids.append(idx)
                        metadatas.append({"sport": text[:2]})

            # 批量存入
            collection.add(documents=documents, ids=ids, metadatas=metadatas)
            print(f"✅ 成功存入 {len(documents)} 条数据！")
        except FileNotFoundError:
            print(f"❌ 找不到文件: {file_path}，请确保文件在当前目录下。")
    else:
        print(f"✅ 数据库已有 {collection.count()} 条数据，跳过解析。")


# 执行初始化
init_database()

# ==========================================
# 第二部分：大模型与 RAG 核心逻辑
# ==========================================
# 注意: 确保你的 ZHIPUAI_API_KEY 已经配置在环境变量中
client = ZhipuAI()


def function_fn(prompt, show):
    # 1. 把用户输入的内容丢到聊天框
    show.append({"role": "user", "content": prompt})

    # ================= RAG 检索步骤 =================
    # 去向量数据库里检索最相关的 3 条亚运会信息
    results = collection.query(
        query_texts=[prompt],
        n_results=3
    )

    # 提取检索到的文本
    retrieved_docs = results.get("documents", [[]])[0]
    context = "\n".join(retrieved_docs)

    # ================= RAG 增强步骤 =================
    # 构造 System Prompt，把检索到的资料塞给大模型
    system_prompt = f"""你是一个专业的亚运会知识助手。
请严格根据以下【参考资料】来回答用户的问题。
如果参考资料中没有相关信息，请直接回答“参考资料中未提及”，绝对不要编造。

【参考资料】：
{context}
"""

    # 将历史的聊天记录和最新的 System Prompt 组合起来发给大模型
    # 把 system prompt 放在最前面，保证大模型知道自己的角色和参考资料
    messages_for_ai = [{"role": "system", "content": system_prompt}] + show

    # ================= 大模型生成步骤 =================
    try:
        res = client.chat.completions.create(
            model="glm-4-flash",  # 建议使用智谱目前免费的 glm-4-flash 模型（注：你原代码写的 glm-5.3-flashx 可能会报错）
            messages=messages_for_ai
        )
        ai_reply = res.choices[0].message.content
    except Exception as e:
        ai_reply = f"调用大模型失败，请检查API Key或网络。错误信息：{e}"

    # 将AI回复的内容也丢到聊天框里面去
    show.append({"role": "assistant", "content": ai_reply})

    # 返回更新后的聊天记录，并清空输入框
    return show, ""


# ==========================================
# 第三部分：Gradio UI 界面
# ==========================================
with gr.Blocks(title="亚运会 RAG 问答助手") as demo:
    gr.Markdown("# 🏅 2026年爱知·名古屋亚运会 RAG 问答助手")
    gr.Markdown("基于向量数据库检索与大模型生成的智能问答，你可以问我：*谁获得了游泳金牌？* 或 *体操女子团体冠军是谁？*")

    # 显示的聊天组件
    show = gr.Chatbot(height=600)   # Gradio新版建议加上 type="messages"

    # 用户输入组件
    with gr.Row():
        input_txt = gr.Textbox(label="输入", placeholder="请输入你要询问的关于亚运会的问题...", scale=4)
        submit_btn = gr.Button("发送", scale=1)

    # 绑定事件 (回车提交 & 点击按钮提交)
    input_txt.submit(fn=function_fn, inputs=[input_txt, show], outputs=[show, input_txt])
    submit_btn.click(fn=function_fn, inputs=[input_txt, show], outputs=[show, input_txt])

# 启动应用 (注意缩进，原本你的代码这里缩进错了)
if __name__ == '__main__':
    demo.launch()