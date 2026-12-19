# Incident Runbook (sample)

## CrashLoopBackOff
1. Check pod events first: `kubectl describe pod <pod> -n <namespace>`
2. Read previous container logs: `kubectl logs <pod> -n <namespace> --previous`
3. Check the last termination reason and exit code before changing anything.

## OOMKilled / Exit Code 137
- Exit code 137 means the container was killed, usually by the kernel OOM killer
  when it crossed its memory limit.
- Compare memory requests/limits with actual usage and heap settings.
- For JVM services, check that -Xmx plus native memory fits inside the limit.
- Short-term fix: raise the memory limit if the node has capacity.
- Long-term fix: find the leak or oversized cache; add memory alerts at 80% of limit.

## ImagePullBackOff
- Verify image name/tag, registry credentials, and node network access.

## Pending Pod
- Check node capacity, taints/tolerations, and PVC binding.
