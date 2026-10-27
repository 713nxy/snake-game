"""
向量数据库就是专门存储向量的数据库,存储的向量可以是文本,语义,语音,图片,视频等向量内容
与传统的向量数据库相比,向量数据库可以存储更多非结构的内容
本次我们使用的向量数据库 chromadb 向量
优缺点:
    优点: 小,开源,使用简单
    缺点: 自带的向量模型太差了,所以我们在使用的时候,我们使用 embedding-3 替换 自带的向量模型
使用之前需要安装好向量数据库
    pip install chromadb
"""
# 导包
import chromadb
# 创建客户端
chromadb_client = chromadb.Client()
"""
存储这个向量数据库
    存储的路径:
        /   => 根目录
        ./  => 当前目录
        ../ => 上一级的目录
"""
persistentclient = chromadb.PersistentClient("./db")
# 创建一个名字叫做 my_collection 数据库
collection = persistentclient.get_or_create_collection(name="my_collection1")
# 往数据库里面添加内容
collection.add(
    documents=["这个怎么卖","这个价钱是多少","我想要这个","这是一个苹果","我喜欢水果"], # 存储到向量数据库的文本
    ids=["1","2","3","4","5"] # 使用ids充当每一条数据的身份证,表示数据的唯一性
)
# 从向量数据库里面来进行检索
results = collection.query(
    query_texts=["我想要买水果"], # 从向量数据库里面进行检索
    n_results=1, # 从向量数据库里面检索出几个最相似的答案
)
# 输出换这个结果
print(results.get("documents"))
"""
当我们第一次运行的时候,他会默认的下载一个模型
all-MiniLM-L6-v2 是一个轻量级的文本嵌入模型(Embedding Model)
"""