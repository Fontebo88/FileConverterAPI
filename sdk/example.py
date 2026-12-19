from uce_sdk import UCEClient

# 1) Point to your running UCE API
client = UCEClient(
    base_url="http://127.0.0.1:8000",
    api_key="dev-local-key",  # must match UCE_API_KEY on the server
    timeout=60,
)

# 2) Health check
print(client.health())

# 3) Convert a file
# output_path = client.convert_file("input.docx", "pdf", "output.pdf")
# print("Saved:", output_path)

# 4) Or convert bytes in memory
converted = client.convert_bytes("hello.txt", b"Hello from SDK", "html")
print(converted.decode("utf-8")[:120])
