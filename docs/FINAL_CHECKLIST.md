# Final Human Pre-Submission Checklist

This checklist covers everything that requires live AWS, Langfuse, OpenAI, or browser access and cannot be verified from the repository alone.

---

## 1. Confirm Live Deployment & Port Isolation
- On the EC2 server (`ssh -i ~/.ssh/agrivibe-key.pem ubuntu@<EC2_PUBLIC_IP>`):
  ```bash
  cd ~/agrivibe/agrivibes
  docker compose -f compose.yaml -f compose.prod.yaml ps
  ss -tlnp | grep -E '7860|8000|8001|5432'
  stat -c '%a %n' .env   # Expect 600 .env
  ```
- From your laptop:
  ```bash
  nc -zv -w 5 <EC2_PUBLIC_IP> 7860       # Must succeed
  nc -zv -w 5 <EC2_PUBLIC_IP> 8000       # Must time out
  nc -zv -w 5 <EC2_PUBLIC_IP> 8001       # Must time out
  nc -zv -w 5 <EC2_PUBLIC_IP> 5432       # Must time out
  curl -sI --max-time 20 http://<EC2_PUBLIC_IP>:7860/
  ```
- In **AWS EC2 Console → Security Groups**: capture a screenshot showing only `TCP 7860` public and `TCP 22` restricted to `<YOUR_IP>/32`.

## 2. Capture Langfuse Trace URLs for `docs/evaluation.md`
- Open `http://<EC2_PUBLIC_IP>:7860` and run the manual scenarios in `docs/evaluation.md` (Sections 4 & 5), clicking 👍/👎 on replies.
- Open **Langfuse (`https://cloud.langfuse.com`) → Tracing**, filter by `environment = production`, and replace `"Captured in Langfuse"` in `docs/evaluation.md` with the actual trace URLs (or attach screenshots).

## 3. Confirm Cost Controls
- **OpenAI:** Confirm with your course mentor that the organization spending limit is active.
- **AWS Budgets:** Open **AWS Billing & Cost Management → Budgets** and screenshot your budget alert.

## 4. Record the Demo Video
- Follow `docs/demo-script.md` (6–7 minutes): architecture overview, Case 4 memory & restart persistence + `docker compose exec` isolation/`DELETE /memory`, Case 7 Sinhala & mixed-language examples, unregistered-field failure scenario, and live Langfuse trace.

## 5. Final PR & CI Eval Gate
- Push your final branch, open a Pull Request to `main`, and verify all 4 GitHub Actions workflows (`Backend`, `Frontend`, `FieldSat`, `Compose build`) — including `eval-gate` — are **green**.

## 6. Teardown After Assessment
- Follow `docs/deployment.md` Section 8:
  1. `docker compose -f compose.yaml -f compose.prod.yaml down -v`
  2. Terminate EC2 instance, verify no orphaned EBS volumes or Elastic IPs, delete EC2 key pair + local `.pem`
  3. Revoke/delete server API keys (OpenAI, Pinecone, Copernicus, Langfuse) and rotate `ADMIN_API_KEY`
  4. Screenshot `$0` ongoing charges in AWS Billing
