# Build the main image first:  docker build -t cutguard-ai:latest .
FROM cutguard-ai:latest
CMD ["python", "worker.py"]
