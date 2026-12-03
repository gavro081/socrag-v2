# AgentCore Runtime runs ARM64 containers; CDK builds this image for linux/arm64.
FROM public.ecr.aws/docker/library/python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agent.py .

RUN useradd --create-home agent
USER agent

EXPOSE 8080
CMD ["python", "agent.py"]
