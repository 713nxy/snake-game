# 导包
import gradio as gr
from zhipuai import ZhipuAI
# 创建聊天客户端
# 注意: 这里面不需要编写api_key,原因就是我们把key配置到环境变量里面去了
client = ZhipuAI()
"""
prompt => 就是用户输入的内容
show => 需要显示的那个聊天框
"""
# 和AI聊天的消息,都往这里面写
"""
你想要让AI有记忆功能,那么需要将你输入的和AI回复的都要丢到这个memory里面去
然后我们和AI聊天的时候,直接把这个memory丢给AI聊天
"""
def function_fn(prompt,show):
    # 我们需要把用户输入的内容丢到那个聊天框里面去
    show.append({"role":"user","content":prompt})
    # 和AI大模型进行交互
    res = client.chat.completions.create(
        model="glm-5.3-flashx",
        messages=show
    )
    # 将AI回复的内容也要丢到聊天框里面去
    """
    和AI聊天的时候有三种角色
        user => 用户 => 我们用户给AI提问的角色
        system => 系统 => 让AI充当一个系统角色,让AI的回复更加的准确
        assistant => 助手 => 让AI来充当一个助手
    """
    show.append({"role":"assistant","content":res.choices[0].message.content})
    # 还要在返回的时候,把用户输入电脑内容给清空一下
    return show,""

with gr.Blocks() as demo:
    # 编写一个标题
    gr.Markdown("# 和AI聊天1")
    gr.Markdown("## <center>和AI聊天2</center>")
    gr.Markdown("###  和AI聊天3")
    # 用户输入问题
    input_txt = gr.Textbox(label="输入",placeholder="请输入你要询问的问题!")
    # 显示的组件
    show = gr.Chatbot(height=600)
    """
    点击事件 => click,回车事件 => submit
    用户要输入一个问题,按回车键(submit事件),把你的问题传入到函数当中
    在函数当中,把用户的问题去和AI大模型进行交互
    然后把AI回复的内容给显示出来
    组件.click(fn=函数,inputs=函数的参数,outputs=函数的返回值)
    """
    input_txt.submit(fn=function_fn,inputs=[input_txt,show],outputs=[show,input_txt])

if __name__ == '__main__':
    demo.launch()







