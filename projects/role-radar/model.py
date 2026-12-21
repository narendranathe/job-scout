"""CPU embedding with an immutable MiniLM revision. No remote Python or pickled weights."""
from pathlib import Path
from urllib.request import urlopen
import shutil
import os
import time
import numpy as np

REV = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
MODEL = "sentence-transformers/all-MiniLM-L6-v2"
VERSION = f"minilm-{REV[:12]}-v1"
DIM = 384


def model_file(remote):
    root = Path(os.environ.get('RADAR_MODEL_DIR', '.model')) / REV
    root.mkdir(parents=True, exist_ok=True)
    path = root / Path(remote).name
    if not path.is_file():
        for attempt in range(3):
            try:
                with urlopen(f"https://huggingface.co/{MODEL}/resolve/{REV}/{remote}", timeout=90) as src:
                    with path.with_suffix('.part').open('wb') as fp:
                        shutil.copyfileobj(src, fp)
                path.with_suffix('.part').replace(path)
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
    return str(path)


class Encoder:
    def __init__(self):
        from tokenizers import Tokenizer
        import onnxruntime as ort
        self.tok = Tokenizer.from_file(model_file('tokenizer.json'))
        self.tok.enable_truncation(max_length=256)
        self.tok.enable_padding(pad_id=0, pad_token='[PAD]')
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(model_file('onnx/model.onnx'), opts, providers=['CPUExecutionProvider'])
        self.names = {item.name for item in self.session.get_inputs()}

    def embed(self, texts, batch=16):
        output = []
        for start in range(0, len(texts), batch):
            tokens = self.tok.encode_batch(texts[start:start+batch])
            ids = np.asarray([x.ids for x in tokens], dtype=np.int64)
            mask = np.asarray([x.attention_mask for x in tokens], dtype=np.int64)
            inputs = dict(input_ids=ids, attention_mask=mask, token_type_ids=np.zeros_like(ids))
            hidden = self.session.run(None, {k:v for k,v in inputs.items() if k in self.names})[0]
            pooled = (hidden * mask[..., None]).sum(1) / mask.sum(1, keepdims=True)
            output.extend((pooled / np.linalg.norm(pooled, axis=1, keepdims=True)).astype('<f4'))
        return np.asarray(output, dtype='<f4').reshape(-1, DIM)

