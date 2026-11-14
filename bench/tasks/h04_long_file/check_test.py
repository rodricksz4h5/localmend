import utils
def test_l():
    assert utils.clamp(15, 0, 10) == 10 and utils.clamp(-3, 0, 10) == 0 and utils.clamp(5, 0, 10) == 5
    assert utils.helper_7(2) == 14 and utils.helper_79(1) == 79
