"""The small transformer, including that cached decoding matches decoding every prefix again."""

import pytest
import torch

from training.mt.common import BOS, EOS, PAD
from training.mt.model import TinyTransformer


def tiny(vocab: int = 40, **overrides) -> TinyTransformer:
    settings = {
        "vocab_size": vocab,
        "d_model": 16,
        "layers": 2,
        "heads": 2,
        "d_ff": 32,
        "dropout": 0.0,
    }
    settings.update(overrides)
    return TinyTransformer(**settings).eval()


def uncached(model: TinyTransformer, source: torch.Tensor, limit: int) -> list[list[int]]:
    """Greedy decoding the slow way: the whole prefix goes through the decoder at every step."""
    memory, padding = model.encode(source)
    rows = []
    for row in range(source.shape[0]):
        prefix = torch.full((1, 1), BOS)
        out: list[int] = []
        for _ in range(limit):
            logits = model.decode(prefix, memory[row : row + 1], padding[row : row + 1])[0, -1]
            logits[PAD] = float("-inf")
            chosen = int(logits.argmax())
            out.append(PAD if EOS in out else chosen)
            prefix = torch.cat([prefix, torch.tensor([[chosen]])], dim=1)
        rows.append(out)
    return rows


def test_forward_gives_a_logit_per_target_position():
    model = tiny()
    source = torch.tensor([[5, 6, 7, 2]])
    target = torch.tensor([[2, 8, 9]])
    assert model(source, target).shape == (1, 3, 40)
    assert model.head.weight is model.embed.weight
    assert model.parameter_count() == sum(p.numel() for p in model.parameters())


def test_padded_source_positions_change_nothing():
    model = tiny()
    bare = torch.tensor([[5, 6, 7, 3]])
    padded = torch.tensor([[5, 6, 7, 3, PAD, PAD]])
    assert torch.equal(model.generate(bare, 5), model.generate(padded, 5))


def test_refuses_a_sequence_longer_than_it_holds():
    model = tiny(max_length=4)
    with pytest.raises(ValueError, match="exceeds"):
        model.encode(torch.ones((1, 5), dtype=torch.long))


def test_cached_generation_matches_uncached_decoding():
    torch.manual_seed(0)
    model = tiny(vocab=30)
    source = torch.tensor([[5, 6, 7, 3, PAD], [8, 9, 3, PAD, PAD], [4, 5, 6, 7, 3]])
    output = model.generate(source, 6)
    expected = uncached(model, source, 6)
    assert output.shape[1] <= 6
    for row in range(source.shape[0]):
        assert output[row].tolist() == expected[row][: output.shape[1]]


def test_generation_ends_at_eos_or_the_limit_and_pads_the_rest():
    model = tiny()
    output = model.generate(torch.tensor([[5, 6, 3]]), 4)
    row = output[0].tolist()
    assert 1 <= len(row) <= 4
    if EOS in row:
        assert set(row[row.index(EOS) + 1 :]) <= {PAD}
    else:
        assert len(row) == 4
    assert PAD not in row[: row.index(EOS)] if EOS in row else PAD not in row


def test_training_moves_the_loss_down():
    torch.manual_seed(0)
    model = tiny(vocab=20, dropout=0.0)
    optimizer = torch.optim.Adam(model.parameters(), lr=0.01)
    source = torch.tensor([[5, 6, 7, 3], [8, 9, 3, PAD]])
    target = torch.tensor([[2, 10, 11, 3], [2, 12, 3, PAD]])
    losses = []
    for _ in range(40):
        optimizer.zero_grad()
        logits = model(source, target[:, :-1])
        loss = torch.nn.functional.cross_entropy(
            logits.reshape(-1, 20), target[:, 1:].reshape(-1), ignore_index=PAD
        )
        loss.backward()
        optimizer.step()
        losses.append(float(loss.detach()))
    assert losses[-1] < losses[0]
