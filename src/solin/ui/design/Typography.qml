pragma Singleton
import QtQuick

QtObject {
    // Partial fonts let Qt resolve the family and unspecified attributes from the control.
    readonly property font strong: ({ weight: Font.DemiBold })
    readonly property font regular: ({ weight: Font.Normal })
    readonly property font caption: ({ pixelSize: 12 })
    readonly property font captionStrong: ({ pixelSize: caption.pixelSize, weight: strong.weight })
    readonly property font secondary: ({ pixelSize: 13 })
    readonly property font secondaryStrong: ({ pixelSize: secondary.pixelSize, weight: strong.weight })
    readonly property font body: ({ pixelSize: 14 })
    readonly property font bodyStrong: ({ pixelSize: body.pixelSize, weight: strong.weight })
    readonly property font row: ({ pixelSize: 15 })
    readonly property font rowStrong: ({ pixelSize: row.pixelSize, weight: strong.weight })
    readonly property font lead: ({ pixelSize: 16 })
    readonly property font leadStrong: ({ pixelSize: lead.pixelSize, weight: strong.weight })
    readonly property font bodyLarge: ({ pixelSize: 18 })
    readonly property font bodyLargeStrong: ({ pixelSize: bodyLarge.pixelSize, weight: strong.weight })

    readonly property font groupTitle: ({ pixelSize: 17, weight: strong.weight })
    readonly property font panelTitle: ({ pixelSize: 21, weight: strong.weight })
    readonly property font compactTitle: ({ pixelSize: 22, weight: strong.weight })
    readonly property font title: ({ pixelSize: 28, weight: strong.weight })
    readonly property font pageTitle: ({
        pixelSize: compactTitle.pixelSize, weight: strong.weight, preferTypoLineMetrics: true
    })
    readonly property font pageSubtitle: ({ pixelSize: secondary.pixelSize, preferTypoLineMetrics: true })

    readonly property font tabular: ({ features: { "tnum": 1 } })
    function timerDigits(family: string, size: int): font {
        return Qt.font({family, pixelSize: size, weight: strong.weight,
            kerning: false, features: tabular.features})
    }
    readonly property font timestamp: ({ pixelSize: caption.pixelSize, features: tabular.features })

    // Text glyphs have independent optical sizes.
    readonly property font disclosureGlyph: ({ pixelSize: 24 })

    readonly property int minimumResultSize: 16
    readonly property font bannerTitle: ({ pixelSize: 42, weight: strong.weight })
    readonly property font compactBannerTitle: ({ pixelSize: 34, weight: strong.weight })
}
