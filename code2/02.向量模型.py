# 导包
from zhipuai import ZhipuAI
# 创建客户端
client = ZhipuAI()

# 封装向量模型
def get_embedding(text):
    res = client.embeddings.create(
        model="embedding-3",
        input=text, # 注意: text是一个列表
    )
    # print(res.data[0].embedding)
    # print(len(res.data[0].embedding))
    # print("----------")
    # print(res.data[1].embedding)
    # print(len(res.data[1].embedding))
    return [x.embedding for x in res.data]

if __name__ == '__main__':
    # 定义一个列表
    input_txt = [
        "甜蜜蜜",
        "你小的甜蜜蜜"
    ]
    res = get_embedding(input_txt)
    print(res[0])
    print(res[1])

