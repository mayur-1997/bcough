###################################################################################################
#
# Copyright (C) 2022 Maxim Integrated Products, Inc. All Rights Reserved.
#
# Maxim Integrated Products, Inc. Default Copyright Notice:
# https://www.maximintegrated.com/en/aboutus/legal/copyrights.html
#
###################################################################################################
"""
2-class cough classification network for AI85

Classes:
    0 = cough
    1 = non_cough

Supported feature-channel variants:
    --arch ai85coughnet_2c_1ch   # Mel
    --arch ai85coughnet_2c_2ch   # Mel + Delta
    --arch ai85coughnet_2c_3ch   # Mel + Delta + Delta-Delta
"""
from torch import nn

import ai8x


class AI85CoughNet(nn.Module):
    """
    Define CNN model for 2-class cough detection.

    num_channels=1:
        Mel

    num_channels=2:
        Mel + Delta

    num_channels=3:
        Mel + Delta + Delta-Delta
    """
    def __init__(self, num_classes=2, num_channels=1, dimensions=(128, 128),
                 fc_inputs=16, bias=False, **kwargs):
        super().__init__()

        assert dimensions[0] == dimensions[1]  # only square supported
        dim = dimensions[0]

        self.conv1 = ai8x.FusedConv2dReLU(
            num_channels, 16, 3, padding=1, bias=bias, **kwargs
        )

        pad = 2 if dim == 28 else 1
        self.conv2 = ai8x.FusedMaxPoolConv2dReLU(
            16, 32, 3, pool_size=2, pool_stride=2, padding=pad, bias=bias, **kwargs
        )
        dim //= 2
        if pad == 2:
            dim += 2

        self.conv3 = ai8x.FusedMaxPoolConv2dReLU(
            32, 64, 3, pool_size=2, pool_stride=2, padding=1, bias=bias, **kwargs
        )
        dim //= 2

        self.conv4 = ai8x.FusedMaxPoolConv2dReLU(
            64, 32, 3, pool_size=2, pool_stride=2, padding=1, bias=bias, **kwargs
        )
        dim //= 2

        self.conv5 = ai8x.FusedMaxPoolConv2dReLU(
            32, 32, 3, pool_size=2, pool_stride=2, padding=1, bias=bias, **kwargs
        )
        dim //= 2

        self.conv6 = ai8x.FusedConv2dReLU(
            32, fc_inputs, 3, padding=1, bias=bias, **kwargs
        )

        self.fc = ai8x.Linear(
            fc_inputs * dim * dim, num_classes, bias=True, wide=True, **kwargs
        )

        for m in self.modules():
            if isinstance(m, nn.Conv2d):
                nn.init.kaiming_normal_(m.weight, mode='fan_out', nonlinearity='relu')

    def forward(self, x):  # pylint: disable=arguments-differ
        """Forward prop"""
        x = self.conv1(x)
        x = self.conv2(x)
        x = self.conv3(x)
        x = self.conv4(x)
        x = self.conv5(x)
        x = self.conv6(x)
        x = x.view(x.size(0), -1)
        x = self.fc(x)
        return x


def ai85coughnet_2c_1ch(pretrained=False, **kwargs):
    """
    Constructs a 2-class, 1-channel AI85CoughNet model.
    Use for Mel input.
    """
    assert not pretrained
    kwargs.pop('num_classes', None)
    kwargs.pop('num_channels', None)
    return AI85CoughNet(num_classes=2, num_channels=1, **kwargs)


def ai85coughnet_2c_2ch(pretrained=False, **kwargs):
    """
    Constructs a 2-class, 2-channel AI85CoughNet model.
    Use for Mel + Delta input.
    """
    assert not pretrained
    kwargs.pop('num_classes', None)
    kwargs.pop('num_channels', None)
    return AI85CoughNet(num_classes=2, num_channels=2, **kwargs)


def ai85coughnet_2c_3ch(pretrained=False, **kwargs):
    """
    Constructs a 2-class, 3-channel AI85CoughNet model.
    Use for Mel + Delta + Delta-Delta input.
    """
    assert not pretrained
    kwargs.pop('num_classes', None)
    kwargs.pop('num_channels', None)
    return AI85CoughNet(num_classes=2, num_channels=3, **kwargs)


def ai85coughnet(pretrained=False, **kwargs):
    """
    Default legacy alias: 2-class, 1-channel model.
    """
    assert not pretrained
    kwargs.pop('num_classes', None)
    kwargs.pop('num_channels', None)
    return AI85CoughNet(num_classes=2, num_channels=1, **kwargs)


models = [
    {
        'name': 'ai85coughnet_2c_1ch',
        'min_input': 1,
        'dim': 2,
    },
    {
        'name': 'ai85coughnet_2c_2ch',
        'min_input': 1,
        'dim': 2,
    },
    {
        'name': 'ai85coughnet_2c_3ch',
        'min_input': 1,
        'dim': 2,
    },
    {
        'name': 'ai85coughnet',
        'min_input': 1,
        'dim': 2,
    },
]