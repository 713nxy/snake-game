# 导包
import numpy as np # numpy需要下载 => pip install numpy
from numpy import dot # 做COS余弦计算的
from numpy.linalg import norm # 做欧式距离的计算的
from zhipuai import ZhipuAI

# 创建客户端
client = ZhipuAI()

# 计算COS余弦,越大越相似
def cos_sim(a,b):
    # 公式不需要背,了解一下
    return dot(a,b) / (norm(a) * norm(b))

# 计算欧式距离,越小越详细
def l2(a,b):
    return norm(np.asarray(a) - np.asarray(b))

# 封装一个获取向量数据的函数
def get_embedding(text):
    res = client.embeddings.create(
        model="embedding-3",
        input=text
    )
    # 将AI回复的向量数据返回的数据
    return [x.embedding for x in res.data]

if __name__ == '__main__':
    # 定义一个文本
    query = "我要买水果"
    documents = [
        "水果摊在家门口",
        "那边有🍇",
        "乔丹是芝加哥公牛队之神",
        "文渊你好啊",
        "喜欢吃水果"
    ]
    # 先把文本转换成相似度
    query_vet = get_embedding([query])[0]
    # 将那堆话也要转换成向量
    doc_vet = get_embedding(documents)
    print("使用COS余弦来进行自己和自己比较")
    res1 = cos_sim(query_vet,query_vet)
    print(res1)
    print("使用COS余弦将query_vet和doc_vet每一项进行比较")
    for vet in doc_vet:
        print(cos_sim(query_vet, vet))

    print("使用欧式距离来进行自己和自己比较")
    res2 = l2(query_vet,query_vet)
    print(res2)
    print("使用欧式距离将query_vet和doc_vet每一项进行比较")
    for vet in doc_vet:
        print(l2(query_vet, vet))


