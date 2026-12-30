Private Declare PtrSafe Function GetTickCount Lib "kernel32" () As Long

' Cell F1 says what to do, so the tests can try different endings with one file.
Sub btn_run_macro()
    Dim orders As Worksheet, copied As Workbook, number As Integer
    Set orders = ThisWorkbook.Worksheets("Orders")
    Select Case orders.Range("F1").Value
        Case "fail"
            orders.Range("A1:D7").RemoveDuplicates Columns:=2, Header:=xlYes
        Case "never end"
            Do
                DoEvents
            Loop
        Case "close"
            orders.Range("G1").Value = "ran"
            ThisWorkbook.Close True
        Case "quit"
            Application.Quit
        Case Else
            orders.Range("G1").Value = Application.WorksheetFunction.Sum(orders.Range("D2:D7"))
            ThisWorkbook.Worksheets.Add(After:=orders).Name = "Report"
            orders.Copy
            Set copied = ActiveWorkbook
            copied.SaveAs ThisWorkbook.Path & "\copy.xlsx", 51
            copied.Close False
            number = FreeFile
            Open ThisWorkbook.Path & "\notes.txt" For Output As #number
            Print #number, "made by the macro"
            Close #number
    End Select
End Sub
