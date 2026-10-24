"""可以独立运行或由宿主导入的 Flask 应用。"""

from flask import Flask, jsonify, request

app = Flask(__name__)


@app.get("/")
def index():
    """提供用于验证域名分发的简单页面。"""
    return "<html lang='zh-CN'><meta charset='utf-8'><h1>MiniHost 示例服务</h1></html>"


@app.route("/api/echo", methods=["GET", "POST"])
def echo():
    """返回请求信息，供部署时验证路径、参数和请求体。"""
    return jsonify(
        service="hello", path=request.path, query=request.args.to_dict(),
        body=request.get_json(silent=True), scheme=request.scheme,
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
