# 3D Printer on Demand for FreeCAD

This workbench estimates the cost of printing a part and shows printability checks inside FreeCAD. You can compare materials, colors and quantities before deciding whether to order.

**Development version 1.0.0** targets FreeCAD 1.0 and later. Desktop testing and Addon Index review are pending.

## Try a part

1. Open a document with at least one solid. Select the objects you want to price. Selecting a face or edge includes its whole object. An empty selection includes the visible solids in the model.
2. Switch to the **3D Printer on Demand** workbench and open **Get a print price**. Check the selection in the task panel. Cancel here to avoid sending a file.
3. Request a price in the panel. Check the dimensions in millimeters and review the printability results. The upload limit is 4.5 MB.
4. Optionally, choose **Order this part** to create a project and open it in your browser. Payment takes place on the website. A quote does not place an order.

## Data sent for a quote

Only use parts you have permission to share. When you request a quote, the workbench exports an STL to a temporary file and sends it to [3D Printer on Demand](https://3dprinterondemand.com/) over HTTPS. The request includes the mesh, a generic filename, your quote options and software version information. The workbench uses a generic project label for handoff. The geometry itself can reveal a design.

Changing material, color or quantity can trigger another request using the stored upload ID. The workbench may send the mesh again when the stored quote is unavailable or you change the scale. The temporary STL is removed after the upload attempt. Removing the local file does not delete the server copy. Links opened from the workbench identify FreeCAD as the referral source.

## Build and test

Run from the repository root using Python 3.11. The offline tests use stand-ins for FreeCAD and Qt.

```sh
python -m unittest discover -s tests -v
python tools/build_package.py
```

For a local desktop test, extract the generated ZIP into the FreeCAD user data directory's `Mod` folder. Verify that `Mod/PrinterOnDemand/package.xml` exists, then restart FreeCAD. To uninstall, close FreeCAD and remove only that workbench folder.

Start with a simple box. Check cancellation, scale, hidden solids, selection and the no-document case before testing the quote service. Use synthetic geometry for connected tests. Stop before payment. Record the operating system and FreeCAD version with each result.

## Project scope

This independent workbench connects to the 3D Printer on Demand service. FreeCAD is a compatibility reference. The project is maintained by Stratford Wood Works LLC. No FreeCAD endorsement is implied.

## Support and license

Send reproducible steps and version details to [support](mailto:quotes@3dprinterondemand.com). Omit private models, project links and customer details.

Copyright 2026 Stratford Wood Works LLC. Distributed under the [GNU Lesser General Public License, version 2.1 or later](LICENSE).
