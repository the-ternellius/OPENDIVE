"""An element flush with a frame edge should count its visible pixels only."""
import numpy as np
import pytest

from opendive import reflex


@pytest.mark.parametrize("x,y", [(0, 60), (129, 60), (60, 0), (60, 129), (129, 129)])
def test_flat_target_flush_with_frame_boundary(x, y):
    frame = np.zeros((160, 160, 4), dtype=np.uint8)
    frame[..., 3] = 255
    frame[50:81, 50:81, :3] = (255, 140, 46)
    target = reflex.learn(frame, 65, 65)
    assert target is not None
    frame[..., :3] = 0
    frame[y:y + 31, x:x + 31, :3] = (255, 140, 46)
    hit = reflex.find(frame, target)
    assert reflex.sure(hit) and reflex.same_element(frame, hit, target)
    assert x <= hit.x < x + 31 and y <= hit.y < y + 31


@pytest.mark.parametrize("x,y,w,h", [
    (110, 110, 50, 50), (0, 60, 25, 31), (135, 60, 25, 31), (0, 60, 37, 31),
    (60, 0, 31, 25), (60, 135, 31, 25), (60, 123, 31, 37), (135, 135, 25, 25),
])
def test_reject_wrong_size_at_frame_boundary(x, y, w, h):
    frame = np.zeros((160, 160, 4), dtype=np.uint8)
    frame[..., 3] = 255
    frame[50:81, 50:81, :3] = (255, 140, 46)
    target = reflex.learn(frame, 65, 65)
    frame[..., :3] = 0
    frame[y:y + h, x:x + w, :3] = (255, 140, 46)
    hit = reflex.find(frame, target)
    assert not (reflex.sure(hit) and reflex.same_element(frame, hit, target))


def test_nearby_disconnected_stripe_does_not_remove_size_tolerance():
    frame = np.zeros((160, 160, 4), dtype=np.uint8)
    frame[..., 3] = 255
    frame[50:81, 50:81, :3] = (255, 140, 46)
    target = reflex.learn(frame, 65, 65)
    frame[..., :3] = 0
    frame[50:81, 5:37, :3] = (255, 140, 46)
    frame[:, 0, :3] = (255, 140, 46)
    hit = reflex.find(frame, target)
    assert reflex.sure(hit) and reflex.same_element(frame, hit, target)
