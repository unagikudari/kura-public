#!/bin/sh
# In Git since 2026-12-05 (owner: tools live in Git and reach the nodes from Git); declared per node in
# tagger/deploy/nodes.json "units" and installed by scripts/tagger_deploy.py apply.
# kura-cc-tagger 2026-11-30 (kuralead): while a LoRA training runs, raise the training flag: the on-demand vision judge
# refuses to start and the Kura tagger worker yields (order: training > judge > tagger). 2026-11-30 08:47: a judge
# request during training took 12.5 GB and animal-body-anima-v1 hit CUDA OOM.
# 2026-12-04 (primary-cc-2 measured, kuralead): the flag used to rise as soon as train-window.sh started, ~4 minutes before
# the trainer touched the GPU (CI stop 78 s, ComfyUI wait 36 s, model loading 110 s). It now rises when the trainer
# process itself starts (*train_network.py and the other sd-scripts trainers), before it loads the text encoder and
# the DiT, so caching on the GPU is still covered.
# 2026-12-05 (kuralead): it falls when the trainer exits. One window runs one training (train-window.sh RUN; the next
# window starts only after restore, when the queue runner timer is back), so restore's minutes belong to the tagger
# again; the judge's socket stays stopped until restore anyway.
FLAG=$HOME/.local/state/kura-tagger/lora-training-yield
TRAINER="(train_network|sdxl_train|train_db|flux_train|anima_train)[a-z_]*\.py"
# 2026-12-05 (primary-cc-2): train-window.sh runs from the lora extension now
# (~/.cache/kura-extensions/lora/ops/trainer/train-window.sh, systemd-run train-<name>.service), not ~/lora-train/;
# matching only "lora-train/train-window.sh" kept the flag down all day, and a tagger learning job kept the GPU beside
# training 145 (15:49-16:01). Any path ending in /train-window.sh counts.
WINDOW="/train-window\.sh"
mkdir -p "$(dirname "$FLAG")"
while :; do
  if pgrep -f "$WINDOW" >/dev/null && pgrep -f "$TRAINER" >/dev/null; then
    echo "trainer $(date +%s)" > "$FLAG"
  else
    rm -f "$FLAG"
  fi
  sleep 5
done
